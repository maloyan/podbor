"""A dead model provider must not kill the demo: a provider chain with a circuit breaker, and a code-only degraded mode
when the whole chain is down. Fakes only, no network."""
import json

import pytest
from fastapi.testclient import TestClient

from app.agent import policy, prompts
from app.agent.failover import FailoverLLM, is_provider_failure
from app.agent.llm import LLMClient, LLMError, LLMResponse, Usage
from app.agent.loop import Agent
from app.agent.memory import DialogStore
from app.agent.notify import TelegramNotifier
from app.api.main import create_app
from tests.fakes import FakeCatalog, FakeKB, FakeKP


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class FakeProvider:
    """A provider that fails with `exc` or answers with `answer`; records the messages it saw."""

    def __init__(self, model, exc=None, answer=None, cost=0.0, currency="USD"):
        self.model, self.exc, self.cost, self.currency = model, exc, cost, currency
        self.answer = answer or {"text": "Чем помочь?", "cards": [], "quick_replies": [], "sources": [],
                                 "handoff": False}
        self.seen: list = []

    async def chat(self, messages, tools=None, tool_choice=None, **kw):
        self.seen.append(json.loads(json.dumps(messages, ensure_ascii=False)))
        if self.exc is not None:
            raise self.exc
        return LLMResponse(content=json.dumps(self.answer, ensure_ascii=False), usage=Usage(100, 10, self.cost,
                                                                                            self.currency),
                           model=self.model)


MSGS = [{"role": "system", "content": "s"}, {"role": "user", "content": "клиент [тел]"}]


@pytest.mark.parametrize("err,yes", [
    ("HTTP 402: no credit", True), ("HTTP 401: bad key", True), ("HTTP 403: x", True), ("HTTP 429: slow", True),
    ("HTTP 503: down", True), ("ConnectError: refused", True), ("ReadTimeout: ", True), ("no choices: {}", True),
    ("HTTP 400: bad request", False), ("stream broke after the first text: x", False),
])
def test_provider_failure_kinds(err, yes):
    assert is_provider_failure(LLMError(err)) is yes


async def test_402_goes_to_the_next_provider_with_the_same_messages():
    a = FakeProvider("cloud/model", exc=LLMError("HTTP 402: no credit"))
    b = FakeProvider("local/qwen", cost=0.0)
    llm = FailoverLLM([("openrouter", a), ("llamacpp", b)], clock=Clock())
    resp = await llm.chat(MSGS, tools=None, model="cloud/fast-model", reasoning="low")
    assert resp.provider == "llamacpp"
    assert a.seen == b.seen == [MSGS]  # the fallback gets exactly what the primary got, nothing more
    assert llm.status()["down"] == ["openrouter"]


async def test_breaker_skips_the_dead_provider_then_retries_after_ttl(monkeypatch):
    monkeypatch.setenv("LLM_DOWN_TTL_S", "120")
    clock = Clock()
    a = FakeProvider("cloud", exc=LLMError("HTTP 402: no credit"))
    b = FakeProvider("local")
    llm = FailoverLLM([("openrouter", a), ("llamacpp", b)], clock=clock)
    await llm.chat(MSGS)
    await llm.chat(MSGS)
    assert len(a.seen) == 1 and len(b.seen) == 2  # the second call skipped the primary at once
    clock.t += 121
    a.exc = None
    resp = await llm.chat(MSGS)
    assert resp.provider == "openrouter" and len(a.seen) == 2
    assert llm.status()["down"] == []


async def test_a_bad_request_is_not_a_provider_failure():
    a = FakeProvider("cloud", exc=LLMError("HTTP 400: bad tool schema"))
    b = FakeProvider("local")
    llm = FailoverLLM([("openrouter", a), ("llamacpp", b)], clock=Clock())
    with pytest.raises(LLMError):
        await llm.chat(MSGS)
    assert b.seen == [] and llm.status()["down"] == []


async def test_whole_chain_down_raises_and_marks_all():
    a = FakeProvider("cloud", exc=LLMError("HTTP 402: x"))
    b = FakeProvider("local", exc=LLMError("ConnectError: refused"))
    llm = FailoverLLM([("openrouter", a), ("llamacpp", b)], clock=Clock())
    with pytest.raises(LLMError):
        await llm.chat(MSGS)
    assert sorted(llm.status()["down"]) == ["llamacpp", "openrouter"]


def test_make_llm_chain_by_env(monkeypatch):
    from app.agent.llm_gigachat import make_llm
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.delenv("LLM_FALLBACKS", raising=False)
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    assert isinstance(make_llm(), LLMClient)  # empty = today's behaviour
    monkeypatch.setenv("LLM_FALLBACKS", "llamacpp, gigachat")
    monkeypatch.setenv("LLAMACPP_BASE_URL", "http://127.0.0.1:18080/v1")
    monkeypatch.setenv("LLAMACPP_MODEL", "/models/q.gguf")
    chain = make_llm()
    assert isinstance(chain, FailoverLLM)
    st = chain.status()
    assert [p["name"] for p in st["providers"]] == ["openrouter", "llamacpp", "gigachat"]
    assert st["providers"][1]["model"] == "/models/q.gguf"
    assert st["providers"][2]["model"].startswith("GigaChat")


# ---------------------------------------------------------------- the loop: provider in usage, degraded mode

def make_agent(tmp_path, llm):
    return Agent(llm=llm, catalog=FakeCatalog(), kb=FakeKB(), kp_builder=FakeKP(tmp_path / "kp"),
                 store=DialogStore(tmp_path / "d.sqlite"), log_dir=tmp_path / "logs",
                 notifier=TelegramNotifier(None, None))


async def run(agent, msg, did=None):
    ev = [e async for e in agent.run_turn(did, msg, None)]
    ans = [e.data for e in ev if e.type == "answer"][0]
    done = [e.data for e in ev if e.type == "done"][0]
    return ans, done, ev


async def test_done_usage_names_the_provider(tmp_path):
    llm = FailoverLLM([("openrouter", FakeProvider("c", exc=LLMError("HTTP 402: x"))),
                       ("llamacpp", FakeProvider("local"))], clock=Clock())
    ans, done, _ = await run(make_agent(tmp_path, llm), "привет")
    assert ans["text"] == "Чем помочь?"
    assert done["usage"]["provider"] == "llamacpp"


@pytest.fixture
def speed_on(monkeypatch):
    monkeypatch.setenv("PREFETCH", "1")
    monkeypatch.setenv("FAST_PATHS", "1")


def dead_chain():
    return FailoverLLM([("openrouter", FakeProvider("c", exc=LLMError("HTTP 402: x"))),
                        ("llamacpp", FakeProvider("l", exc=LLMError("ConnectError: refused")))], clock=Clock())


async def test_chain_down_with_prefetch_hit_answers_by_code(tmp_path, speed_on):
    agent = make_agent(tmp_path, dead_chain())
    ans, done, ev = await run(agent, "Сколько стоит KL4863RAQFS на 50 узлов? Работает ли он на Linux?")
    assert [c["offer_id"] for c in ans["cards"]] == ["1002"]
    assert ans["handoff"] is False and done.get("degraded") is True
    assert "Позвать оператора" in ans["quick_replies"]
    assert ans["text"] and "{{" not in ans["text"]
    assert any(e.type == "step" and e.data.get("tool") == "degraded" for e in ev)


async def test_chain_down_with_no_prefetch_hands_off_honestly(tmp_path, speed_on):
    agent = make_agent(tmp_path, dead_chain())
    ans, done, _ = await run(agent, "здравствуйте, расскажите что-нибудь интересное про вашу компанию")
    assert ans["handoff"] is True and ans["handoff_code"] == "model_unavailable"
    assert ans["text"] == prompts.HANDOFF_TEXTS["model_unavailable"]
    assert done.get("degraded") is True


def test_model_unavailable_code_is_known():
    assert "model_unavailable" in policy.HANDOFF_CODES
    assert policy.HANDOFF_LABELS["model_unavailable"]
    assert prompts.HANDOFF_TEXTS["model_unavailable"]


def test_healthz_reports_the_chain(tmp_path):
    llm = dead_chain()
    agent = make_agent(tmp_path, llm)
    web = tmp_path / "web"
    web.mkdir()
    (web / "index.html").write_text("<html></html>")
    client = TestClient(create_app(agent=agent, web_dir=web))
    body = client.get("/healthz").json()
    assert body["ok"] is True
    assert [p["name"] for p in body["llm_chain"]["providers"]] == ["openrouter", "llamacpp"]
    assert body["llm_chain"]["down"] == []


async def test_chain_down_with_a_search_hit_prices_the_line_by_code(tmp_path, speed_on):
    agent = make_agent(tmp_path, dead_chain())
    ans, done, _ = await run(agent, "Acronis Cyber Protect на 5 ПК, что посоветуете? И как быстро придёт ключ?")
    assert [c["offer_id"] for c in ans["cards"]] == ["5001"] and ans["cards"][0]["quantity"] == 5
    assert ans["handoff"] is False and done.get("degraded") is True
    assert "?" in ans["text"]  # one clarifying question chosen by code


async def test_chain_down_with_a_line_and_no_quantity_asks_the_quantity(tmp_path, speed_on):
    agent = make_agent(tmp_path, dead_chain())
    # the real catalog splits a line by the user band when the quantity is unknown
    agent.catalog.pick_offer = lambda line_id, **kw: {"status": "ambiguous", "offer": None, "split_slot": "band",
                                                      "split_values": ["1-9", "10-49"], "candidates": [],
                                                      "open_slots": ["band"], "nearest": {}, "explain": "диапазон"}
    ans, done, _ = await run(agent, "нужен Acronis Cyber Protect, что посоветуете? И как быстро придёт ключ?")
    assert ans["cards"] == [] and ans["handoff"] is False and done.get("degraded") is True
    assert "Acronis Cyber Protect Standard" in ans["text"] and "Сколько лицензий" in ans["text"]
    assert "Позвать оператора" in ans["quick_replies"]
