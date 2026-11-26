"""A chain of model providers with a circuit breaker, so a dead provider does not kill the turn.

`FailoverLLM([(name, client), ...])` has the same `chat` / `chat_stream` interface as `LLMClient`. On a provider-level
failure of a provider (HTTP 401/402/403/429/5xx, a connect or transport error, a timeout, a 200 with no choices) it
marks that provider as down for LLM_DOWN_TTL_S seconds (default 120) and makes the SAME call on the next provider.
Later calls skip a provider that is down, until its time runs out. A request error (HTTP 400, broken JSON in our own
request) is not a provider failure: it is raised as is, with no failover.

Each client keeps its own adapter (GigaChat translates tools and history itself); the wrapper passes the same masked
messages to each provider and nothing else. A per-call model override (FINAL_MODEL, SUMMARY_MODEL) belongs to the
primary only and is dropped for a fallback. The response carries `provider` = the name of the provider that answered;
its usage and cost come from that provider's own client.
"""
from __future__ import annotations

import inspect
import logging
import os
import re
import time
from typing import Any, Callable

from app.agent.llm import LLMError, LLMResponse

log = logging.getLogger("podbor.llm")

FAIL_RE = re.compile(r"^HTTP (?:401|402|403|429|5\d\d)\b|^(?:Connect|Read|Write|Pool)?Timeout|^Connect\w*Error|"
                     r"^(?:Remote)?ProtocolError|^(?:Network|Transport|Proxy)Error|^ReadError|^WriteError|"
                     r"^no choices|^TimeoutException|GIGACHAT_AUTH_KEY is empty", re.IGNORECASE)


def is_provider_failure(e: BaseException) -> bool:
    """True when the provider itself failed (no credit, bad key, rate limit, down, unreachable, timeout). A wait in
    our own queue (app/agent/gate.py QueueTimeout) is not: the provider is busy, not down."""
    from app.agent.gate import QueueTimeout  # noqa: PLC0415
    if isinstance(e, QueueTimeout):
        return False
    if isinstance(e, TimeoutError):
        return True
    if isinstance(e, LLMError):
        return bool(FAIL_RE.search(str(e).strip()))
    return False


def _accepts(fn: Any, name: str) -> bool:
    try:
        ps = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return name in ps or any(p.kind == p.VAR_KEYWORD for p in ps.values())


class FailoverLLM:
    """Provider chain; the first entry is the primary. Each call goes through the provider's gate (app/agent/gate.py):
    a GatedLLM entry has its own; a plain client gets the per-call timeout of the turn only."""

    gated = True

    def __init__(self, providers: list[tuple[str, Any]], ttl: float | None = None,
                 clock: Callable[[], float] | None = None):
        if not providers:
            raise ValueError("FailoverLLM: no providers")
        self.providers = providers
        self._ttl = ttl
        self.clock = clock or time.monotonic
        self.down_until: dict[str, float] = {}

    @property
    def ttl(self) -> float:
        return float(self._ttl if self._ttl is not None else os.getenv("LLM_DOWN_TTL_S", "120"))

    @property
    def model(self) -> str:
        return str(getattr(self.providers[0][1], "model", ""))

    def is_down(self, name: str) -> bool:
        until = self.down_until.get(name)
        if until is None:
            return False
        if self.clock() >= until:
            self.down_until.pop(name, None)  # the TTL ran out: try the provider again
            return False
        return True

    def status(self) -> dict:
        now = self.clock()
        provs = []
        for name, client in self.providers:
            down = self.is_down(name)
            gate = getattr(client, "gate", None)
            gs = gate.status() if gate is not None else {"in_flight": 0, "waiting": 0, "max_parallel": 0}
            provs.append({"name": name, "model": str(getattr(client, "model", "")), "down": down,
                          "down_for_s": round(self.down_until[name] - now, 1) if down else 0, **gs})
        return {"providers": provs, "down": [p["name"] for p in provs if p["down"]], "ttl_s": self.ttl}

    async def _run(self, method: str, messages: list[dict], kw: dict) -> LLMResponse:
        last: BaseException | None = None
        order = [(n, c) for n, c in self.providers if not self.is_down(n)]
        if not order:
            raise LLMError("all model providers are down: " + ", ".join(n for n, _ in self.providers))
        for i, (name, client) in enumerate(order):
            primary = name == self.providers[0][0]
            fn = getattr(client, method, None) if method == "chat_stream" else None
            if not callable(fn):
                fn = client.chat
            args = {k: v for k, v in kw.items() if _accepts(fn, k)}
            if not primary:
                args.pop("model", None)  # a model id of the primary means nothing to another provider
            try:
                if getattr(client, "gated", False):
                    resp = await fn(messages, **args)
                else:
                    from app.agent.gate import gated_call  # noqa: PLC0415
                    resp = await gated_call(None, fn, messages, **args)
            except BaseException as e:  # noqa: BLE001  classified below; anything else goes up unchanged
                from app.agent.gate import QueueTimeout  # noqa: PLC0415
                if isinstance(e, QueueTimeout):
                    log.info("model provider %s busy (queue), trying the next one: %s", name, str(e)[:120])
                    last = e
                    continue  # busy is not down: no breaker mark
                if not is_provider_failure(e):
                    raise
                self.down_until[name] = self.clock() + self.ttl
                log.warning("model provider %s failed, down for %.0f s: %s", name, self.ttl, str(e)[:200])
                last = e
                continue
            try:
                resp.provider = name
            except AttributeError:
                pass
            if i or not primary:
                log.info("model provider %s answered (fallback)", name)
            return resp
        raise LLMError(f"all model providers failed: {last}")

    async def chat(self, messages: list[dict], tools: list[dict] | None = None, **kw: Any) -> LLMResponse:
        return await self._run("chat", messages, {"tools": tools, **kw})

    async def chat_stream(self, messages: list[dict], tools: list[dict] | None = None, **kw: Any) -> LLMResponse:
        """Streaming on a provider that streams; a provider with no stream gives the whole answer at once."""
        return await self._run("chat_stream", messages, {"tools": tools, **kw})

    async def aclose(self) -> None:
        for _, c in self.providers:
            fn = getattr(c, "aclose", None)
            if callable(fn):
                await fn()
