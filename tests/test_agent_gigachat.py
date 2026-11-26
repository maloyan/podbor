"""GigaChat adapter: fake HTTP transport only, no network."""
import asyncio
import json
import time

import httpx
import pytest

from app.agent.llm import LLMError
from app.agent.llm_gigachat import (GigaChatClient, clean_schema, convert_messages, extract_json, make_llm,
                                    tools_to_functions)
from app.agent.tools import TOOL_SCHEMAS

OAUTH = "https://oauth.test/api/v2/oauth"
API = "https://giga.test/api/v1"


def _token(n=1, ttl_s=1800):
    return httpx.Response(200, json={"access_token": f"tok{n}", "expires_at": int((time.time() + ttl_s) * 1000)})


def _answer(content="", fc=None, usage=(100, 20, 0), state="0199e210-2f13-744c-8fe5-c9a19fe27db7"):
    msg = {"role": "assistant", "content": content}
    if fc:
        msg["function_call"] = fc
        msg["functions_state_id"] = state
    return httpx.Response(200, json={
        "choices": [{"message": msg, "index": 0, "finish_reason": "function_call" if fc else "stop"}],
        "usage": {"prompt_tokens": usage[0], "completion_tokens": usage[1], "total_tokens": usage[0] + usage[1],
                  "precached_prompt_tokens": usage[2]}})


class Fake:
    """Counts token and chat calls; `chat` is a list of responses or a function of the request."""

    def __init__(self, chat, token_ttl=1800):
        self.chat, self.token_ttl = chat, token_ttl
        self.tokens = 0
        self.bodies: list[dict] = []
        self.auth: list[str] = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        if str(req.url) == OAUTH:
            assert req.headers["authorization"] == "Basic KEY"
            assert req.headers["rquid"]
            assert b"scope=GIGACHAT_API_PERS" in req.content
            self.tokens += 1
            return _token(self.tokens, self.token_ttl)
        self.bodies.append(json.loads(req.content))
        self.auth.append(req.headers["authorization"])
        r = self.chat(req) if callable(self.chat) else self.chat.pop(0)
        return r


def _client(fake, **kw):
    kw.setdefault("model", "GigaChat-2-Max")
    return GigaChatClient(auth_key="KEY", transport=httpx.MockTransport(fake), api_url=API, oauth_url=OAUTH,
                          backoff=0.0, **kw)


async def test_token_is_cached_and_shared():
    fake = Fake(lambda req: _answer('{"text": "ok"}'))
    c = _client(fake)
    await c.chat([{"role": "user", "content": "a"}])
    await c.chat([{"role": "user", "content": "b"}])
    assert fake.tokens == 1
    assert fake.auth == ["Bearer tok1", "Bearer tok1"]


async def test_token_refreshes_before_expiry():
    fake = Fake(lambda req: _answer('{"text": "ok"}'), token_ttl=30)  # expires inside the 60 s margin
    c = _client(fake)
    await c.chat([{"role": "user", "content": "a"}])
    await c.chat([{"role": "user", "content": "b"}])
    assert fake.tokens == 2
    assert fake.auth == ["Bearer tok1", "Bearer tok2"]


async def test_401_refreshes_and_retries():
    fake = Fake([httpx.Response(401, json={"message": "Token has expired"}), _answer('{"text": "ok"}')])
    c = _client(fake)
    r = await c.chat([{"role": "user", "content": "a"}])
    assert r.content == '{"text": "ok"}'
    assert fake.tokens == 2
    assert fake.auth == ["Bearer tok1", "Bearer tok2"]


async def test_429_backoff_then_ok_and_400_fails_fast():
    fake = Fake([httpx.Response(429), httpx.Response(503), _answer('{"text": "ok"}')])
    r = await _client(fake).chat([{"role": "user", "content": "a"}])
    assert r.content == '{"text": "ok"}' and len(fake.bodies) == 3
    fake = Fake([httpx.Response(422, json={"message": "Invalid params"})])
    with pytest.raises(LLMError, match="422"):
        await _client(fake).chat([{"role": "user", "content": "a"}])
    assert len(fake.bodies) == 1


def test_clean_schema_nullable_enum_anyof():
    s = {"type": "object", "properties": {
        "note": {"type": ["string", "null"], "description": "примечание"},
        "old": {"type": "integer", "nullable": True, "minimum": 1},
        "kind": {"type": "string", "enum": ["new", "renewal", None]},
        "items": {"type": "array", "maxItems": 20, "items": {"anyOf": [
            {"type": "string"}, {"type": "object", "properties": {"code": {"type": "string"}}, "required": ["code"]}]}},
    }, "required": ["items", "missing"]}
    c = clean_schema(s)
    p = c["properties"]
    assert p["note"] == {"type": "string", "description": "примечание"}
    assert p["old"]["type"] == "integer" and "nullable" not in p["old"] and "minimum" not in p["old"]
    assert "минимум 1" in p["old"]["description"]
    assert p["kind"]["enum"] == ["new", "renewal"]
    assert p["items"]["items"]["type"] == "object" and "anyOf" not in json.dumps(c)
    assert c["required"] == ["items"]


def test_all_our_tools_convert():
    fns = tools_to_functions(TOOL_SCHEMAS)
    assert [f["name"] for f in fns] == [t["function"]["name"] for t in TOOL_SCHEMAS]
    text = json.dumps(fns)
    for bad in ("anyOf", "oneOf", "nullable", "maxItems", '"minimum"'):
        assert bad not in text
    assert all(f["description"] and f["parameters"]["type"] == "object" for f in fns)


def test_history_conversion():
    msgs = [
        {"role": "system", "content": "правила"},
        {"role": "system", "content": "контекст"},
        {"role": "user", "content": "нужен MDaemon"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "gc_0199e210-2f13-744c-8fe5-c9a19fe27db7_0", "type": "function",
             "function": {"name": "catalog_search", "arguments": '{"query": "MDaemon"}'}},
            {"id": "other", "type": "function", "function": {"name": "kb_search", "arguments": '{"query": "НДС"}'}}]},
        {"role": "tool", "tool_call_id": "gc_0199e210-2f13-744c-8fe5-c9a19fe27db7_0", "name": "catalog_search",
         "content": '{"lines": []}'},
        {"role": "tool", "tool_call_id": "other", "name": "kb_search", "content": "plain text"},
        {"role": "user", "content": "ещё"},
    ]
    g = convert_messages(msgs, suffix="!")
    assert g[0] == {"role": "system", "content": "правила\n\nконтекст!"}
    assert [m["role"] for m in g] == ["system", "user", "assistant", "function", "assistant", "function", "user"]
    assert g[2]["function_call"] == {"name": "catalog_search", "arguments": {"query": "MDaemon"}}
    assert g[2]["functions_state_id"] == "0199e210-2f13-744c-8fe5-c9a19fe27db7"
    assert "functions_state_id" not in g[4]
    assert g[3] == {"role": "function", "name": "catalog_search", "content": '{"lines": []}'}
    assert json.loads(g[5]["content"]) == {"result": "plain text"}


async def test_function_call_object_arguments_usage_and_cost():
    fc = {"name": "catalog_search", "arguments": {"query": "почта", "quantity": 50}}
    fake = Fake([_answer(fc=fc, usage=(1000, 50, 14000))])
    c = _client(fake)
    r = await c.chat([{"role": "system", "content": "s"}, {"role": "user", "content": "x"}], tools=TOOL_SCHEMAS)
    body = fake.bodies[0]
    assert body["function_call"] == "auto" and len(body["functions"]) == len(TOOL_SCHEMAS)
    assert "tools" not in body and body["messages"][0]["role"] == "system"
    assert len(r.tool_calls) == 1
    tc = r.tool_calls[0]
    assert tc.name == "catalog_search" and tc.arguments == {"query": "почта", "quantity": 50}
    assert tc.id == "gc_0199e210-2f13-744c-8fe5-c9a19fe27db7_0" and tc.parse_error is None
    assert r.finish_reason == "tool_calls"
    assert r.usage.tokens_in == 15000 and r.usage.cached == 14000 and r.usage.tokens_out == 50
    assert r.usage.currency == "RUB"
    assert r.usage.cost == pytest.approx((1000 + 50) * 650 / 1_000_000)  # GigaChat-2-Max, cached not billed


async def test_string_arguments_and_forced_step_keeps_functions():
    fc = {"name": "kb_search", "arguments": '{"query": "доставка"}'}
    fake = Fake([_answer(fc=fc), _answer('{"text": "готово"}')])
    c = _client(fake)
    msgs = [{"role": "user", "content": "x"}]
    r = await c.chat(msgs, tools=TOOL_SCHEMAS)
    assert r.tool_calls[0].arguments == {"query": "доставка"}
    tc = r.tool_calls[0]
    msgs += [{"role": "assistant", "content": "", "tool_calls": [
        {"id": tc.id, "type": "function", "function": {"name": tc.name, "arguments": json.dumps(tc.arguments)}}]},
        {"role": "tool", "tool_call_id": tc.id, "name": tc.name, "content": "{}"}]
    await c.chat(msgs, tools=None, temperature=0.0)
    body = fake.bodies[1]
    assert body["function_call"] == "none" and body["functions"]
    assert 0 < body["temperature"] < 0.001


async def test_semaphore_serialises_requests():
    active = {"now": 0, "max": 0}

    class Slow(httpx.AsyncBaseTransport):
        async def handle_async_request(self, req):
            if str(req.url) == OAUTH:
                return _token()
            active["now"] += 1
            active["max"] = max(active["max"], active["now"])
            await asyncio.sleep(0.02)
            active["now"] -= 1
            return _answer('{"text": "ok"}')

    c = GigaChatClient(auth_key="KEY", transport=Slow(), api_url=API, oauth_url=OAUTH, concurrency=1)
    rs = await asyncio.gather(*[c.chat([{"role": "user", "content": str(i)}]) for i in range(4)])
    assert len(rs) == 4 and active["max"] == 1


def test_json_extractor():
    plain = '{"text": "a", "cards": []}'
    assert extract_json(plain) == plain
    fenced = 'Вот ответ:\n```json\n{"text": "Привет", "cards": ["1"], "handoff": false}\n```'
    assert json.loads(extract_json(fenced)) == {"text": "Привет", "cards": ["1"], "handoff": False}
    prose = 'Конечно! {"text": "есть аналог {Dr.Web}", "sources": []} Надеюсь, помог.'
    assert json.loads(extract_json(prose))["text"] == "есть аналог {Dr.Web}"
    assert extract_json("Просто текст без JSON") == "Просто текст без JSON"
    two = '{"x": 1} и потом {"text": "главный"}'
    assert json.loads(extract_json(two)) == {"text": "главный"}
    assert extract_json("") == "" and extract_json(None) is None


def test_json_extractor_superquote():
    # seen live on GigaChat-2-Max: its special token stands where a JSON quote should be
    raw = ('{"text": "Два варианта", "cards": [\n    <|superquote|>3850<|superquote|>,\n    <|superquote|>5320'
           '<|superquote|>\n], "sources": [<|superquote|>offer:3850<|superquote|>], "handoff": false}')
    d = json.loads(extract_json(raw))
    assert d["cards"] == ["3850", "5320"] and d["sources"] == ["offer:3850"]
    inside = '{"text": "продукт <|superquote|>Касперский<|superquote|> есть", "cards": []}'
    assert json.loads(extract_json(inside))["text"] == 'продукт "Касперский" есть'


def test_make_llm_switch(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "gigachat")
    monkeypatch.setenv("LLM_MODEL", "GigaChat-2-Pro")
    c = make_llm()
    assert isinstance(c, GigaChatClient) and c.model == "GigaChat-2-Pro"
    assert str(c.verify).endswith("russian_trusted_root_ca.pem")
    for k in ("GIGACHAT_CONCURRENCY", "GIGACHAT_TIMEOUT", "GIGACHAT_SCOPE", "GIGACHAT_VERIFY_SSL"):
        monkeypatch.setenv(k, "")  # empty values from .env.example keep the defaults
    c = GigaChatClient()
    assert c.concurrency == 1 and c.scope == "GIGACHAT_API_PERS" and str(c.verify).endswith(".pem")
    monkeypatch.setenv("GIGACHAT_VERIFY_SSL", "0")
    assert GigaChatClient().verify is False
    monkeypatch.setenv("LLM_PROVIDER", "openrouter")
    assert not isinstance(make_llm(), GigaChatClient)
