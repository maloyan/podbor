"""Self-hosted open-weight model (llama.cpp server, OpenAI-compatible) for the agent.

The base LLMClient builds the request body itself and has no hook for extra fields. This client adds the
fields through a thin httpx transport: the request goes out unchanged except for the merged JSON body.

Switch: LLM_PROVIDER=llamacpp, LLM_BASE_URL=http://<host>:8080/v1, LLM_API_KEY=<server --api-key>, LLM_MODEL=<id
from /v1/models>. Extra fields: LLM_EXTRA_BODY (a JSON object), merged over DEFAULT_EXTRA. Measured setup and
numbers: docs/MODEL_CHOICE.md, section «Своя модель в контуре».
"""
from __future__ import annotations

import json
import os
import re
from typing import Any

import httpx

from app.agent.llm import LLMClient, LLMResponse

# Qwen3.x chat template: thinking off saves 100-160 output tokens (3-5 s on one RTX 3090) per model call.
# cache_prompt: reuse the slot KV cache for the shared prefix (system prompt + earlier steps of the dialog).
DEFAULT_EXTRA: dict[str, Any] = {"chat_template_kwargs": {"enable_thinking": False}, "cache_prompt": True}
THINK_RE = re.compile(r"<think>.*?</think>\s*", re.DOTALL)


def extra_body() -> dict[str, Any]:
    """DEFAULT_EXTRA with LLM_EXTRA_BODY merged on top (top-level keys replace). Bad JSON raises at start-up."""
    raw = os.getenv("LLM_EXTRA_BODY", "").strip()
    extra = dict(DEFAULT_EXTRA)
    if raw:
        user = json.loads(raw)
        if not isinstance(user, dict):
            raise ValueError("LLM_EXTRA_BODY must be a JSON object")
        extra.update(user)
    return extra


class ExtraBodyTransport(httpx.AsyncBaseTransport):
    """Merge extra fields into the JSON body of POST …/chat/completions; pass every other request as is."""

    def __init__(self, extra: dict[str, Any], inner: httpx.AsyncBaseTransport | None = None):
        self.extra = extra
        self.inner = inner or httpx.AsyncHTTPTransport()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.endswith("/chat/completions") and self.extra:
            body = json.loads(await request.aread())
            body.update(self.extra)
            content = json.dumps(body, ensure_ascii=False).encode()
            headers = [(k, v) for k, v in request.headers.raw if k.lower() != b"content-length"]
            request = httpx.Request(request.method, request.url, headers=headers, content=content,
                                    extensions=request.extensions)
        return await self.inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self.inner.aclose()


class LocalLLMClient(LLMClient):
    """LLMClient for llama.cpp: extra request fields, thinking text never reaches the answer. HTTP 503/429 of the
    server = its slot is busy: wait and retry until the turn deadline (LLMClient.busy_wait), never «provider down»."""

    busy_wait = True

    def __init__(self, *args: Any, transport: httpx.AsyncBaseTransport | None = None, **kw: Any):
        super().__init__(*args, transport=ExtraBodyTransport(extra_body(), transport), **kw)

    async def chat(self, *args: Any, **kw: Any) -> LLMResponse:
        resp = await super().chat(*args, **kw)
        if resp.content and "<think>" in resp.content:  # server without a reasoning parser: drop the block
            resp.content = THINK_RE.sub("", resp.content).strip()
        if resp.content and "</think>" in resp.content:  # the template opened the block: only its end is in the text
            resp.content = resp.content.rsplit("</think>", 1)[1].strip()
        return resp
