"""OpenAI-compatible chat client over httpx: tools, retries, timeout, usage and cost."""
from __future__ import annotations

import asyncio
import json
import os
import time
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import httpx
import yaml
from dotenv import load_dotenv

load_dotenv()

MODELS_YAML = Path(__file__).with_name("models.yaml")


class LLMError(RuntimeError):
    """The model call failed after all retries."""


@dataclass
class Usage:
    tokens_in: int = 0
    tokens_out: int = 0
    cost: float = 0.0
    currency: str = "USD"
    cached: int = 0


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict
    parse_error: str | None = None


@dataclass
class LLMResponse:
    content: str | None
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    ms: int = 0
    model: str = ""
    finish_reason: str | None = None
    first_ms: int | None = None  # streaming: time to the first content piece
    provider: str = ""  # app/agent/failover.py: the provider of the chain that answered


@lru_cache(maxsize=1)
def _yaml() -> dict:
    return yaml.safe_load(MODELS_YAML.read_text())


def load_presets() -> dict[str, dict]:
    return _yaml()["presets"]


def price_for(model: str) -> tuple[float, float, str]:
    """Price per 1M tokens (in, out, currency) for a model id; zero when unknown."""
    for p in load_presets().values():
        if p["model"] == model:
            return float(p["price_in"]), float(p["price_out"]), p["currency"]
    return 0.0, 0.0, "USD"


def usd_rub() -> float:
    return float(os.getenv("USD_RUB") or _yaml().get("usd_rub_default", 80.0))


def to_rub(cost: float, currency: str) -> float:
    return cost * usd_rub() if currency == "USD" else cost


def with_cache_marks(messages: list[dict], model: str) -> list[dict]:
    """Mark the first (static) system message as cacheable for Anthropic models on OpenRouter.

    Other providers (OpenAI, DeepSeek, Qwen) cache a repeated prefix on their own.
    """
    if not model.startswith("anthropic/") or not messages or messages[0].get("role") != "system":
        return messages
    first = messages[0]
    if not isinstance(first.get("content"), str):
        return messages
    marked = {"role": "system", "content": [{"type": "text", "text": first["content"],
                                             "cache_control": {"type": "ephemeral"}}]}
    return [marked, *messages[1:]]


NO_RETRY_ERRORS = (httpx.ConnectError, httpx.ConnectTimeout)  # a dead or refusing host: fail fast, no retry storm


class LLMClient:
    """Async chat client. One instance per process; safe for concurrent calls.

    busy_wait: HTTP 429/503 means «busy» (a self-hosted server with its slot taken), not «down»: wait and retry with
    backoff 1, 2, 4 s ... until the turn deadline (app/agent/gate.py QUEUE_CTX), then QueueTimeout."""

    busy_wait = False

    def __init__(self, base_url: str | None = None, api_key: str | None = None, model: str | None = None,
                 timeout: float = 45.0, retries: int = 3, backoff: float = 1.0,
                 transport: httpx.AsyncBaseTransport | None = None):
        self.base_url = (base_url or os.getenv("LLM_BASE_URL") or "https://openrouter.ai/api/v1").rstrip("/")
        self.api_key = api_key if api_key is not None else os.getenv("LLM_API_KEY", "")
        self.model = model or os.getenv("LLM_MODEL") or "qwen/qwen3.7-flash"
        self.timeout = float(os.getenv("LLM_TIMEOUT", timeout))
        self.retries = retries
        self.backoff = backoff
        self._transport = transport
        self._client: httpx.AsyncClient | None = None

    def client(self) -> httpx.AsyncClient:
        """One pooled client per process: no TLS handshake per model call."""
        if self._client is None or self._client.is_closed:
            connect = float(os.getenv("LLM_CONNECT_TIMEOUT_S", "2"))
            self._client = httpx.AsyncClient(timeout=httpx.Timeout(self.timeout, connect=min(connect, self.timeout)),
                                             transport=self._transport,
                                             limits=httpx.Limits(max_connections=50, max_keepalive_connections=20))
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def _body(self, messages: list[dict], tools: list[dict] | None, tool_choice: str | None, temperature: float,
              max_tokens: int, model: str, reasoning: str | None) -> dict[str, Any]:
        messages = with_cache_marks(messages, model)
        body: dict[str, Any] = {"model": model, "messages": messages, "temperature": temperature,
                                "max_tokens": max_tokens}
        if tools:
            body["tools"] = tools
            if tool_choice:
                body["tool_choice"] = tool_choice
        if "openrouter.ai" in self.base_url:
            body["usage"] = {"include": True}
            # reasoning: the per-call router of the loop (off for a turn that code already answered in part), else
            # LLM_REASONING=off|low|medium|high, else the model default (OpenRouter `reasoning`)
            mode = (reasoning or os.getenv("LLM_REASONING", "")).strip().lower()
            if mode in ("off", "none", "0", "false"):
                body["reasoning"] = {"enabled": False}
            elif mode in ("low", "medium", "high"):
                body["reasoning"] = {"effort": mode}
            # LLM_PROVIDER_SORT=latency|throughput|price: OpenRouter provider routing (unset = OpenRouter default)
            sort = os.getenv("LLM_PROVIDER_SORT", "").strip().lower()
            if sort in ("latency", "throughput", "price"):
                body["provider"] = {"sort": sort}
        return body

    def _busy_pause(self, k: int, status: int) -> float | None:
        """Busy mode: the pause before retry k, or QueueTimeout when it would pass the turn deadline. None = not in
        busy mode (the normal retry rules apply)."""
        if not self.busy_wait or status not in (429, 503):
            return None
        from app.agent.gate import QUEUE_CTX, QueueTimeout, min_call_s  # noqa: PLC0415
        q = QUEUE_CTX.get()
        if q is None:
            return None
        pause = self.backoff * (2 ** min(k, 5))
        if time.monotonic() + pause + min_call_s() > q.deadline:
            raise QueueTimeout(f"queue: the model server is busy (HTTP {status}) up to the turn deadline")
        return pause

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json", "X-Title": "podbor"}

    async def chat_stream(self, messages: list[dict], tools: list[dict] | None = None,
                          tool_choice: str | None = None, temperature: float = 0.2, max_tokens: int = 1500,
                          model: str | None = None, reasoning: str | None = None,
                          on_text: Any = None) -> LLMResponse:
        """The same call in streaming mode: `on_text(delta)` gets each piece of the content as it comes.

        Retries only before the first content piece; after it a failure raises LLMError (the client already saw
        part of the stream through the loop's checked sentences)."""
        model = model or self.model
        body = self._body(messages, tools, tool_choice, temperature, max_tokens, model, reasoning)
        body["stream"] = True
        if "openrouter.ai" not in self.base_url:
            # the OpenAI-compatible way to get usage in a stream (vLLM, Ollama, OpenAI); OpenRouter uses `usage`
            body["stream_options"] = {"include_usage": True}
        last: Exception | None = None
        t0 = time.monotonic()
        attempt, busy_k = 0, 0
        while attempt <= self.retries:
            got_text = False
            try:
                async with self.client().stream("POST", f"{self.base_url}/chat/completions", json=body,
                                                headers=self._headers()) as resp:
                    pause = self._busy_pause(busy_k, resp.status_code)
                    if pause is not None:
                        busy_k += 1
                        await resp.aread()
                        await asyncio.sleep(pause)
                        continue
                    if resp.status_code == 429 or resp.status_code >= 500:
                        last = LLMError(f"HTTP {resp.status_code}: {(await resp.aread())[:200]!r}")
                    elif resp.status_code >= 400:
                        raise LLMError(f"HTTP {resp.status_code}: {(await resp.aread())[:300]!r}")
                    else:
                        content: list[str] = []
                        calls: dict[int, dict] = {}
                        usage: dict = {}
                        finish = None
                        first_ms = None
                        async for line in resp.aiter_lines():
                            if not line.startswith("data:"):
                                continue  # ": OPENROUTER PROCESSING" keep-alive comments
                            raw = line[5:].strip()
                            if raw == "[DONE]":
                                break
                            try:
                                chunk = json.loads(raw)
                            except json.JSONDecodeError:
                                continue
                            if chunk.get("error"):
                                raise LLMError(f"stream error: {str(chunk['error'])[:200]}")
                            if chunk.get("usage"):
                                usage = chunk["usage"]
                            for ch in chunk.get("choices") or []:
                                delta = ch.get("delta") or {}
                                if delta.get("content"):
                                    if first_ms is None:
                                        first_ms = int((time.monotonic() - t0) * 1000)
                                    content.append(delta["content"])
                                    got_text = True
                                    if on_text is not None:
                                        on_text(delta["content"])
                                for tc in delta.get("tool_calls") or []:
                                    slot = calls.setdefault(int(tc.get("index") or 0), {"id": None, "name": "",
                                                                                         "args": []})
                                    slot["id"] = tc.get("id") or slot["id"]
                                    fn = tc.get("function") or {}
                                    if fn.get("name"):
                                        slot["name"] += fn["name"]
                                    if fn.get("arguments"):
                                        slot["args"].append(fn["arguments"])
                                finish = ch.get("finish_reason") or finish
                        data = {"choices": [{"message": {
                            "content": "".join(content) or None,
                            "tool_calls": [{"id": c["id"], "function": {"name": c["name"],
                                                                        "arguments": "".join(c["args"]) or "{}"}}
                                           for _, c in sorted(calls.items())]},
                            "finish_reason": finish}], "usage": usage}
                        out = self._parse(data, model, int((time.monotonic() - t0) * 1000))
                        out.first_ms = first_ms
                        return out
            except NO_RETRY_ERRORS as e:
                raise LLMError(f"{type(e).__name__}: {e}") from e
            except (httpx.TimeoutException, httpx.TransportError) as e:
                last = LLMError(f"{type(e).__name__}: {e}")
            if got_text:
                raise LLMError(f"stream broke after the first text: {last}")
            if attempt < self.retries:
                await asyncio.sleep(self.backoff * (2 ** attempt))
            attempt += 1
        raise LLMError(str(last))

    async def chat(self, messages: list[dict], tools: list[dict] | None = None,
                   tool_choice: str | None = None, temperature: float = 0.2,
                   max_tokens: int = 1500, model: str | None = None, reasoning: str | None = None) -> LLMResponse:
        model = model or self.model
        body = self._body(messages, tools, tool_choice, temperature, max_tokens, model, reasoning)
        headers = self._headers()
        last: Exception | None = None
        t0 = time.monotonic()
        attempt, busy_k = 0, 0
        while attempt <= self.retries:
            try:
                resp = await self.client().post(f"{self.base_url}/chat/completions", json=body, headers=headers)
                pause = self._busy_pause(busy_k, resp.status_code)
                if pause is not None:
                    busy_k += 1
                    await asyncio.sleep(pause)
                    continue
                if resp.status_code == 429 or resp.status_code >= 500:
                    last = LLMError(f"HTTP {resp.status_code}: {resp.text[:200]}")
                elif resp.status_code >= 400:
                    raise LLMError(f"HTTP {resp.status_code}: {resp.text[:300]}")
                else:
                    data = resp.json()
                    if "choices" not in data:  # some providers return 200 with an error body
                        last = LLMError(f"no choices: {str(data)[:200]}")
                    else:
                        return self._parse(data, model, int((time.monotonic() - t0) * 1000))
            except NO_RETRY_ERRORS as e:
                raise LLMError(f"{type(e).__name__}: {e}") from e
            except (httpx.TimeoutException, httpx.TransportError) as e:
                last = LLMError(f"{type(e).__name__}: {e}")
            if attempt < self.retries:
                await asyncio.sleep(self.backoff * (2 ** attempt))
            attempt += 1
        raise LLMError(str(last))

    @staticmethod
    def _parse(data: dict, model: str, ms: int) -> LLMResponse:
        choice = data["choices"][0]
        msg = choice.get("message") or {}
        calls = []
        for i, tc in enumerate(msg.get("tool_calls") or []):
            fn = tc.get("function") or {}
            raw = fn.get("arguments") or "{}"
            err = None
            try:
                args = raw if isinstance(raw, dict) else json.loads(raw)
                if not isinstance(args, dict):
                    args, err = {}, "arguments are not an object"
            except json.JSONDecodeError as e:
                args, err = {}, f"bad JSON arguments: {e}"
            calls.append(ToolCall(id=tc.get("id") or f"call_{i}", name=fn.get("name", ""), arguments=args,
                                  parse_error=err))
        u = data.get("usage") or {}
        tin, tout = int(u.get("prompt_tokens") or 0), int(u.get("completion_tokens") or 0)
        cached = int((u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
        pin, pout, cur = price_for(model)
        if u.get("cost") is not None and cur == "USD":
            cost = float(u["cost"])  # OpenRouter reports the real charge, with cache discounts
        else:
            cost = ((tin - cached) * pin + cached * pin * 0.1 + tout * pout) / 1_000_000
        return LLMResponse(content=msg.get("content"), tool_calls=calls,
                           usage=Usage(tin, tout, cost, cur, cached), ms=ms, model=model,
                           finish_reason=choice.get("finish_reason"))
