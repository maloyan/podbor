"""Wave 7, items 2 and 8: many clients on one slow model slot = a queue, not failures. Fakes only, no network."""
import asyncio
import json
import time

import httpx
import pytest

from app.agent.failover import FailoverLLM
from app.agent.gate import Gate, GatedLLM, QueueTimeout
from app.agent.llm import LLMClient, LLMError, LLMResponse, Usage
from app.agent.loop import Agent
from app.agent.memory import DialogStore
from app.agent.notify import TelegramNotifier
from tests.fakes import FakeCatalog, FakeKB, FakeKP

ANSWER = {"text": "Чем помочь?", "cards": [], "quick_replies": [], "sources": [], "handoff": False}


class SlowProvider:
    """One model slot: a second call at the same time is an error (like a llama.cpp server with one slot)."""

    def __init__(self, delay=0.05):
        self.delay, self.busy, self.order, self.model = delay, 0, [], "slow"

    async def chat(self, messages, tools=None, **kw):
        self.busy += 1
        try:
            if self.busy > 1:
                raise LLMError("HTTP 503: slot busy")
            await asyncio.sleep(self.delay)
            self.order.append(messages[-1]["content"])
            return LLMResponse(content=json.dumps(ANSWER, ensure_ascii=False), usage=Usage(10, 5))
        finally:
            self.busy -= 1


def make_agent(tmp_path, llm, deadline=30.0):
    return Agent(llm=llm, catalog=FakeCatalog(), kb=FakeKB(), kp_builder=FakeKP(tmp_path / "kp"),
                 store=DialogStore(tmp_path / "d.sqlite"), log_dir=tmp_path / "logs",
                 notifier=TelegramNotifier(None, None), turn_deadline=deadline, call_timeout=5)


async def test_six_turns_on_one_slot_queue_in_order(tmp_path):
    prov = SlowProvider(0.05)
    llm = GatedLLM("llamacpp", prov, Gate("llamacpp", 1))
    agent = make_agent(tmp_path, llm)

    async def turn(i):
        return [e async for e in agent.run_turn(None, f"привет {i}", None)]
    results = []
    for i in range(6):  # started in this order, all at once
        results.append(asyncio.ensure_future(turn(i)))
        await asyncio.sleep(0.001)
    evs = await asyncio.gather(*results)
    for ev in evs:
        ans = [e.data for e in ev if e.type == "answer"][0]
        done = [e.data for e in ev if e.type == "done"][0]
        assert ans["text"] == "Чем помочь?" and not done.get("degraded") and done["usage"]["calls"] == 1
    assert prov.order == [f"привет {i}" for i in range(6)]
    queue_steps = [e.data for ev in evs for e in ev if e.type == "step" and e.data.get("tool") == "queue"]
    assert queue_steps and all(s["label"].startswith("В очереди к модели: перед вами ") for s in queue_steps)
    assert any(s["label"].endswith("перед вами 5") for s in queue_steps)  # the last client saw the true number
    assert llm.gate.status() == {"in_flight": 0, "waiting": 0, "max_parallel": 1}


async def test_wait_does_not_count_against_the_call_timeout(tmp_path):
    prov = SlowProvider(0.3)
    llm = GatedLLM("llamacpp", prov, Gate("llamacpp", 1))
    agent = make_agent(tmp_path, llm)
    agent.call_timeout = 0.5  # each call fits; the third waits 0.6 s in the queue
    evs = await asyncio.gather(*[_collect(agent, f"q{i}") for i in range(3)])
    assert all(not [e for e in ev if e.type == "done"][0].data.get("degraded") for ev in evs)


async def _collect(agent, msg):
    return [e async for e in agent.run_turn(None, msg, None)]


async def test_queue_past_the_deadline_goes_to_code_not_a_bare_handoff(tmp_path, monkeypatch):
    monkeypatch.setenv("PREFETCH", "1")
    monkeypatch.setenv("FAST_PATHS", "1")
    prov = SlowProvider(1.5)
    gate = Gate("llamacpp", 1)
    llm = FailoverLLM([("llamacpp", GatedLLM("llamacpp", prov, gate))])
    agent = make_agent(tmp_path, llm, deadline=2.0)
    agent.call_timeout = 1.8
    t0 = time.monotonic()
    evs = await asyncio.gather(_collect(agent, "привет"), _collect(agent, "хотим защитить почту на 20 сотрудников"))
    assert time.monotonic() - t0 < 3.5
    second = [e.data for e in evs[1] if e.type == "answer"][0]
    assert second["handoff"] is False and "?" in second["text"]  # code-only question, not a hand-off
    assert llm.status()["down"] == []  # a queue timeout never marks the provider down


async def test_gate_fifo_and_status():
    gate = Gate("x", 1)
    order = []

    async def job(i):
        async with gate.slot(deadline=time.monotonic() + 5, on_wait=None):
            order.append(i)
            await asyncio.sleep(0.01)
    tasks = [asyncio.ensure_future(job(i)) for i in range(4)]
    await asyncio.sleep(0.001)
    assert gate.status()["in_flight"] == 1 and gate.status()["waiting"] == 3
    await asyncio.gather(*tasks)
    assert order == [0, 1, 2, 3] and gate.status()["waiting"] == 0


async def test_gate_gives_up_before_the_deadline():
    gate = Gate("x", 1)
    async with gate.slot(deadline=time.monotonic() + 5, on_wait=None):
        with pytest.raises(QueueTimeout):
            async with gate.slot(deadline=time.monotonic() + 0.2, on_wait=None):
                pass
    assert gate.status() == {"in_flight": 0, "waiting": 0, "max_parallel": 1}


def test_queue_timeout_is_not_a_provider_failure():
    from app.agent.failover import is_provider_failure
    assert not is_provider_failure(QueueTimeout("queue: wait past the turn deadline"))


def test_make_llm_gates(monkeypatch):
    from app.agent.llm_gigachat import make_llm
    monkeypatch.delenv("LLM_FALLBACKS", raising=False)
    monkeypatch.delenv("LLM_MAX_PARALLEL", raising=False)
    monkeypatch.delenv("LLAMACPP_MAX_PARALLEL", raising=False)
    monkeypatch.setenv("LLM_PROVIDER", "llamacpp")
    llm = make_llm()
    assert isinstance(llm, GatedLLM) and llm.gate.max_parallel == 1
    monkeypatch.setenv("LLAMACPP_MAX_PARALLEL", "2")
    assert make_llm().gate.max_parallel == 2
    monkeypatch.setenv("LLM_PROVIDER", "")
    monkeypatch.setenv("LLM_FALLBACKS", "llamacpp")
    chain = make_llm()
    st = chain.status()["providers"]
    assert [p["max_parallel"] for p in st] == [0, 2] and all("in_flight" in p and "waiting" in p for p in st)


# ---------------------------------------------------------------- item 8 and fast failure of a dead host

async def test_busy_503_of_the_self_hosted_server_waits_and_retries(monkeypatch):
    from app.agent.gate import QUEUE_CTX, QueueCtx
    n = {"calls": 0}

    def handler(request):
        n["calls"] += 1
        if n["calls"] <= 2:
            return httpx.Response(503, json={"error": "busy"})
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}], "usage": {}})
    from app.agent.llm_local import LocalLLMClient
    c = LocalLLMClient(base_url="http://local/v1", api_key="k", model="m", transport=httpx.MockTransport(handler),
                       backoff=0.01)
    c.retries = 1  # the chain setting: the busy wait is not bounded by it
    tok = QUEUE_CTX.set(QueueCtx(deadline=time.monotonic() + 5, call_timeout=5, on_wait=None))
    try:
        r = await c.chat([{"role": "user", "content": "x"}])
    finally:
        QUEUE_CTX.reset(tok)
    assert r.content == "ok" and n["calls"] == 3


async def test_busy_503_past_the_deadline_is_a_queue_timeout():
    from app.agent.gate import QUEUE_CTX, QueueCtx
    from app.agent.llm_local import LocalLLMClient
    c = LocalLLMClient(base_url="http://local/v1", api_key="k", model="m", backoff=0.2,
                       transport=httpx.MockTransport(lambda r: httpx.Response(503, json={"error": "busy"})))
    tok = QUEUE_CTX.set(QueueCtx(deadline=time.monotonic() + 0.5, call_timeout=5, on_wait=None))
    try:
        with pytest.raises(QueueTimeout):
            await c.chat([{"role": "user", "content": "x"}])
    finally:
        QUEUE_CTX.reset(tok)


async def test_dead_host_fails_fast_with_no_retry_storm():
    calls = {"n": 0}

    def refuse(request):
        calls["n"] += 1
        raise httpx.ConnectError("refused", request=request)
    c = LLMClient(base_url="http://127.0.0.1:9/v1", api_key="k", model="m", transport=httpx.MockTransport(refuse))
    t0 = time.monotonic()
    with pytest.raises(LLMError):
        await c.chat([{"role": "user", "content": "x"}])
    assert time.monotonic() - t0 < 0.5 and calls["n"] == 1


def test_connect_timeout_is_short(monkeypatch):
    monkeypatch.delenv("LLM_CONNECT_TIMEOUT_S", raising=False)
    c = LLMClient(base_url="http://x/v1", api_key="k", model="m")
    assert c.client().timeout.connect <= 2.0
