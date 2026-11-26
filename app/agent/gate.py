"""A per-provider concurrency gate: many clients on one slow model slot make a queue, not failures (wave 7).

Observed: 4 jurors on the self-hosted model (one GPU slot, ~10 s per call). The calls waited in the model server's
own queue past the client timeout, and 14 of 17 turns became `model_unavailable` hand-offs.

- `Gate(name, max_parallel)`: at most `max_parallel` calls in flight; the others wait in FIFO order. max_parallel 0 =
  no limit (the gate only counts the calls in flight for /healthz).
- The WAIT does not count against the per-call timeout; it counts against the turn deadline. The loop puts the turn
  deadline, the per-call timeout and a progress callback into the context variable QUEUE_CTX; `gated_call` waits for a
  slot until the deadline, then runs the call with the per-call timeout.
- While a call waits, the callback gets the true number of calls ahead (in flight + earlier waiters); the loop sends
  it to the widget as the step «В очереди к модели: перед вами N».
- A wait that would pass the turn deadline raises QueueTimeout. It is not a provider failure: the breaker does not
  mark the provider down; the chain tries the next provider, else the turn answers by code (degraded mode).
- Env: LLM_MAX_PARALLEL (default 0) for a cloud provider, LLAMACPP_MAX_PARALLEL (default 1) for the self-hosted one,
  LLM_QUEUE_MIN_CALL_S (default 1.0): the minimum time a call needs, so the wait stops that much before the deadline.
"""
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import os
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, AsyncIterator, Callable

from app.agent.llm import LLMError, LLMResponse


class QueueTimeout(LLMError):
    """The wait for a model slot (or a busy self-hosted server) would pass the turn deadline."""


@dataclass
class QueueCtx:
    deadline: float                              # time.monotonic() of the turn deadline
    call_timeout: float | None                   # per-call timeout, counted from the moment the slot is free
    on_wait: Callable[[int], None] | None = None  # progress: the number of calls ahead


QUEUE_CTX: contextvars.ContextVar[QueueCtx | None] = contextvars.ContextVar("podbor_llm_queue", default=None)


def min_call_s() -> float:
    return float(os.getenv("LLM_QUEUE_MIN_CALL_S", "1.0"))


class Gate:
    """FIFO concurrency gate of one provider."""

    def __init__(self, name: str, max_parallel: int = 0):
        self.name = name
        self.max_parallel = max(0, int(max_parallel))
        self.in_flight = 0
        self._waiters: deque[asyncio.Future] = deque()
        self.ema: float | None = None  # mean duration of a call (s), for the «will not make it» estimate

    def status(self) -> dict:
        return {"in_flight": self.in_flight, "waiting": len(self._waiters), "max_parallel": self.max_parallel}

    @contextlib.asynccontextmanager
    async def slot(self, deadline: float | None, on_wait: Callable[[int], None] | None) -> AsyncIterator[None]:
        if self.max_parallel <= 0:
            self.in_flight += 1
            try:
                yield
            finally:
                self.in_flight -= 1
            return
        await self._acquire(deadline, on_wait)
        t = time.monotonic()
        try:
            yield
        finally:
            self._release(time.monotonic() - t)

    async def _acquire(self, deadline: float | None, on_wait: Callable[[int], None] | None) -> None:
        if self.in_flight < self.max_parallel and not self._waiters:
            self.in_flight += 1
            return
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._waiters.append(fut)
        last = None
        try:
            while True:
                if fut in self._waiters:
                    ahead = self.in_flight + self._waiters.index(fut)
                    if on_wait is not None and ahead != last:
                        last = ahead
                        try:
                            on_wait(ahead)
                        except Exception:  # noqa: BLE001  progress is a convenience
                            pass
                    if deadline is not None:
                        left = deadline - time.monotonic()
                        rounds = (self._waiters.index(fut) // self.max_parallel) + 1
                        if left <= min_call_s() or (self.ema and rounds * self.ema + self.ema > left):
                            raise QueueTimeout(f"queue: {ahead} ahead, the wait would pass the turn deadline")
                wait = 0.5 if deadline is None else max(0.01, min(0.5, deadline - time.monotonic() - min_call_s()))
                try:
                    await asyncio.wait_for(asyncio.shield(fut), timeout=wait)
                    return  # the slot was handed over by _release (in_flight already counts it)
                except asyncio.TimeoutError:
                    continue
        except BaseException:
            if fut in self._waiters:
                self._waiters.remove(fut)
            elif fut.done() and not fut.cancelled():
                self._release(None)  # the slot came at the same moment: pass it on
            raise

    def _release(self, dur: float | None) -> None:
        if dur is not None:
            self.ema = dur if self.ema is None else 0.7 * self.ema + 0.3 * dur
        while self._waiters:
            f = self._waiters.popleft()
            if not f.done():
                f.set_result(True)  # hand the slot over: in_flight stays the same
                return
        self.in_flight -= 1


async def gated_call(gate: Gate | None, fn: Callable[..., Any], *args: Any, **kw: Any) -> LLMResponse:
    """Wait for a slot of `gate` (until the turn deadline of QUEUE_CTX), then run the call with the per-call timeout.
    With no QUEUE_CTX (an old caller) there is no deadline and no timeout here: the caller applies its own."""
    q = QUEUE_CTX.get()
    cm = gate.slot(q.deadline if q else None, q.on_wait if q else None) if gate is not None \
        else contextlib.nullcontext()
    async with cm:
        coro = fn(*args, **kw)
        if q is None or not q.call_timeout:
            return await coro
        t = max(0.05, min(q.call_timeout, q.deadline - time.monotonic()))
        try:
            return await asyncio.wait_for(coro, timeout=t)
        except asyncio.TimeoutError as e:
            raise TimeoutError("model call timeout") from e


class GatedLLM:
    """One provider behind a gate; the same chat / chat_stream interface as LLMClient."""

    gated = True

    def __init__(self, name: str, client: Any, gate: Gate | None = None):
        self.name, self.client = name, client
        self.gate = gate or Gate(name, 0)

    @property
    def model(self) -> str:
        return str(getattr(self.client, "model", ""))

    def __getattr__(self, item: str) -> Any:  # retries, timeout, base_url ... of the wrapped client
        return getattr(self.client, item)

    async def chat(self, messages: list[dict], tools: list[dict] | None = None, **kw: Any) -> LLMResponse:
        return await gated_call(self.gate, self.client.chat, messages, tools=tools, **kw)

    async def chat_stream(self, messages: list[dict], tools: list[dict] | None = None, **kw: Any) -> LLMResponse:
        fn = getattr(self.client, "chat_stream", None)
        if not callable(fn):
            kw.pop("on_text", None)
            fn = self.client.chat
        return await gated_call(self.gate, fn, messages, tools=tools, **kw)

    def status(self) -> dict:
        p = {"name": self.name, "model": self.model, "down": False, "down_for_s": 0, **self.gate.status()}
        return {"providers": [p], "down": [], "ttl_s": 0}

    async def aclose(self) -> None:
        fn = getattr(self.client, "aclose", None)
        if callable(fn):
            await fn()


def max_parallel_for(name: str) -> int:
    """LLAMACPP_MAX_PARALLEL (default 1) for the self-hosted provider; LLM_MAX_PARALLEL (default 0) for the others."""
    if name == "llamacpp":
        return int(os.getenv("LLAMACPP_MAX_PARALLEL") or "1")
    return int(os.getenv("LLM_MAX_PARALLEL") or "0")
