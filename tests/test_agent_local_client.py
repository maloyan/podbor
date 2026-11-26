"""LocalLLMClient (llama.cpp): extra request fields, thinking text removed, no network."""
import json

import httpx
import pytest

from app.agent.llm_local import DEFAULT_EXTRA, LocalLLMClient, extra_body


def _ok(content=None, tool_calls=None):
    msg = {"role": "assistant", "content": content}
    if tool_calls:
        msg["tool_calls"] = tool_calls
    return httpx.Response(200, json={"choices": [{"message": msg, "finish_reason": "stop"}],
                                     "usage": {"prompt_tokens": 13311, "completion_tokens": 88,
                                               "prompt_tokens_details": {"cached_tokens": 13307}}})


def _client(handler):
    return LocalLLMClient(base_url="http://127.0.0.1:18080/v1", api_key="k", model="/models/q.gguf",
                          transport=httpx.MockTransport(handler), backoff=0.0)


async def test_default_extra_fields_are_sent(monkeypatch):
    monkeypatch.delenv("LLM_EXTRA_BODY", raising=False)
    seen = {}

    def handler(req):
        seen.update(json.loads(req.content))
        assert req.headers["authorization"] == "Bearer k"
        assert int(req.headers["content-length"]) == len(req.content)
        return _ok(content='{"text": "ok"}')

    r = await _client(handler).chat([{"role": "user", "content": "привет"}], max_tokens=50)
    assert seen["chat_template_kwargs"] == {"enable_thinking": False}
    assert seen["cache_prompt"] is True
    assert seen["max_tokens"] == 50 and seen["model"] == "/models/q.gguf"
    assert seen["messages"][0]["content"] == "привет"
    assert r.content == '{"text": "ok"}'
    assert r.usage.cached == 13307 and r.usage.cost == 0.0


async def test_env_extra_body_overrides_defaults(monkeypatch):
    monkeypatch.setenv("LLM_EXTRA_BODY", '{"chat_template_kwargs": {"enable_thinking": true}, "top_k": 20}')
    seen = {}

    def handler(req):
        seen.update(json.loads(req.content))
        return _ok(content="x")

    await _client(handler).chat([{"role": "user", "content": "x"}])
    assert seen["chat_template_kwargs"] == {"enable_thinking": True}
    assert seen["top_k"] == 20 and seen["cache_prompt"] is True


def test_bad_extra_body_fails_at_start(monkeypatch):
    monkeypatch.setenv("LLM_EXTRA_BODY", "[1, 2]")
    with pytest.raises(ValueError):
        extra_body()
    monkeypatch.setenv("LLM_EXTRA_BODY", "")
    assert extra_body() == DEFAULT_EXTRA


async def test_think_block_is_removed_and_tool_calls_parse(monkeypatch):
    monkeypatch.delenv("LLM_EXTRA_BODY", raising=False)

    def handler(req):
        return _ok(content="<think>клиент знает продукт</think>\n{\"text\": \"Нашёл\"}",
                   tool_calls=[{"id": "c1", "type": "function",
                                "function": {"name": "catalog_search",
                                             "arguments": '{"query": "MDaemon Standard", "quantity": 25}'}}])

    r = await _client(handler).chat([{"role": "user", "content": "x"}],
                                    tools=[{"type": "function", "function": {"name": "catalog_search"}}])
    assert r.content == '{"text": "Нашёл"}'
    assert r.tool_calls[0].arguments == {"query": "MDaemon Standard", "quantity": 25}


async def test_other_requests_pass_unchanged(monkeypatch):
    monkeypatch.delenv("LLM_EXTRA_BODY", raising=False)
    from app.agent.llm_local import ExtraBodyTransport

    def handler(req):
        return httpx.Response(200, json={"echo": req.content.decode() or None})

    async with httpx.AsyncClient(transport=ExtraBodyTransport(DEFAULT_EXTRA, httpx.MockTransport(handler))) as c:
        r = await c.post("http://h/tokenize", json={"content": "a"})
    assert json.loads(r.json()["echo"]) == {"content": "a"}
