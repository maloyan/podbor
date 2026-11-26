import json

import httpx
import pytest

from app.agent.llm import LLMClient, LLMError, load_presets, price_for


def _ok(content=None, tool_calls=None, usage=(120, 30)):
    msg = {"role": "assistant", "content": content}
    if tool_calls:
        msg["tool_calls"] = tool_calls
    return httpx.Response(200, json={"choices": [{"message": msg, "finish_reason": "stop"}],
                                     "usage": {"prompt_tokens": usage[0], "completion_tokens": usage[1]}})


def _client(handler, **kw):
    transport = httpx.MockTransport(handler)
    return LLMClient(base_url="https://x.test/v1", api_key="k", model="qwen/qwen3.7-flash",
                     transport=transport, backoff=0.0, **kw)


async def test_tool_calls_are_parsed():
    def handler(req):
        body = json.loads(req.content)
        assert body["model"] == "qwen/qwen3.7-flash"
        assert body["tools"][0]["function"]["name"] == "catalog_search"
        assert req.headers["authorization"] == "Bearer k"
        return _ok(tool_calls=[{"id": "a1", "type": "function",
                                "function": {"name": "catalog_search", "arguments": '{"query": "почта"}'}}])

    tools = [{"type": "function", "function": {"name": "catalog_search", "parameters": {"type": "object"}}}]
    r = await _client(handler).chat([{"role": "user", "content": "x"}], tools=tools)
    assert r.tool_calls[0].name == "catalog_search"
    assert r.tool_calls[0].arguments == {"query": "почта"}
    assert r.usage.tokens_in == 120 and r.usage.tokens_out == 30


async def test_bad_tool_arguments_do_not_crash():
    def handler(req):
        return _ok(tool_calls=[{"id": "a1", "type": "function",
                                "function": {"name": "catalog_search", "arguments": "{bad"}}])
    r = await _client(handler).chat([{"role": "user", "content": "x"}])
    assert r.tool_calls[0].arguments == {}
    assert r.tool_calls[0].parse_error


async def test_retry_on_429_and_5xx():
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, json={"error": "rate"})
        if calls["n"] == 2:
            return httpx.Response(502, text="bad gw")
        return _ok(content='{"text": "ok"}')

    r = await _client(handler, retries=3).chat([{"role": "user", "content": "x"}])
    assert r.content == '{"text": "ok"}'
    assert calls["n"] == 3


async def test_no_retry_on_400():
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        return httpx.Response(400, json={"error": "bad"})

    with pytest.raises(LLMError):
        await _client(handler, retries=3).chat([{"role": "user", "content": "x"}])
    assert calls["n"] == 1


async def test_timeout_raises_after_retries():
    def handler(req):
        raise httpx.ReadTimeout("slow")

    with pytest.raises(LLMError):
        await _client(handler, retries=1).chat([{"role": "user", "content": "x"}])


async def test_cost_from_price_table():
    def handler(req):
        return _ok(content="{}", usage=(1_000_000, 1_000_000))
    r = await _client(handler).chat([{"role": "user", "content": "x"}])
    inp, out, cur = price_for("qwen/qwen3.7-flash")
    assert r.usage.cost == pytest.approx(inp + out)
    assert r.usage.currency == cur


def test_presets_have_required_fields():
    presets = load_presets()
    kinds = {p["provider"] for p in presets.values()}
    assert {"openrouter", "yandexgpt", "gigachat", "vllm", "ollama"} <= kinds
    for name, p in presets.items():
        assert {"model", "base_url", "price_in", "price_out", "currency", "tested"} <= set(p), name


def test_unknown_model_costs_zero():
    assert price_for("nope/unknown") == (0.0, 0.0, "USD")


async def test_anthropic_system_prompt_gets_cache_mark_and_reported_cost():
    seen = {}

    def handler(req):
        seen.update(json.loads(req.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}],
                                         "usage": {"prompt_tokens": 1000, "completion_tokens": 10, "cost": 0.0001,
                                                   "prompt_tokens_details": {"cached_tokens": 900}}})
    c = LLMClient(base_url="https://openrouter.ai/api/v1", api_key="k", model="anthropic/claude-haiku-5.5",
                  transport=httpx.MockTransport(handler), backoff=0.0)
    r = await c.chat([{"role": "system", "content": "static"}, {"role": "system", "content": "ctx"},
                      {"role": "user", "content": "x"}])
    assert seen["messages"][0]["content"][0]["cache_control"] == {"type": "ephemeral"}
    assert seen["messages"][1]["content"] == "ctx"
    assert r.usage.cost == 0.0001 and r.usage.cached == 900


async def test_one_shared_http_client():
    import httpx as _httpx
    from app.agent.llm import LLMClient as _C
    ok = {"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}],
          "usage": {"prompt_tokens": 10, "completion_tokens": 2, "prompt_tokens_details": {"cached_tokens": 7}}}
    c = _C(base_url="http://x", api_key="k", model="m",
           transport=_httpx.MockTransport(lambda r: _httpx.Response(200, json=ok)))
    r1 = await c.chat([{"role": "user", "content": "a"}])
    first = c.client()
    await c.chat([{"role": "user", "content": "b"}])
    assert c.client() is first and r1.usage.cached == 7
    await c.aclose()


async def test_reasoning_switch_for_openrouter(monkeypatch):
    seen = []

    def handler(req):
        seen.append(json.loads(req.content).get("reasoning"))
        return _ok(content="ok")

    transport = httpx.MockTransport(handler)
    c = LLMClient(base_url="https://openrouter.ai/api/v1", api_key="k", model="m", transport=transport, backoff=0.0)
    monkeypatch.setenv("LLM_REASONING", "off")
    await c.chat([{"role": "user", "content": "x"}])
    monkeypatch.setenv("LLM_REASONING", "low")
    await c.chat([{"role": "user", "content": "x"}])
    monkeypatch.delenv("LLM_REASONING")
    await c.chat([{"role": "user", "content": "x"}])
    assert seen == [{"enabled": False}, {"effort": "low"}, None]
