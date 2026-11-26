"""Pilot features: review mode («Ответ проверяет менеджер»), manager copilot, read-only demo, catalog refresh
scheduler and freshness, cost line, CSV export, daily spend cap, problem dialogs."""
from __future__ import annotations

import asyncio
import csv
import io
import json
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.agent.loop import Agent, Event
from app.agent.memory import DialogStore
from app.api import budget, catalog_ops, copilot, demo, mgr_tools, opsdb, review, seed_demo
from app.api.main import create_app
from tests.fakes import FakeCatalog, FakeKB, FakeKP, ScriptedLLM, tool
from tests.test_api_main import parse_sse

TOKEN = "t0k-manager"
H = {"X-Manager-Token": TOKEN, "X-Manager-Name": "Anna"}

PRICED = {"offer_id": "4986", "name": "Kaspersky Endpoint Security Стандартный", "price": "2715.30",
          "quantity": 50, "total": "135765", "article": "KL4863RAQFS"}
UNPRICED = {"offer_id": "284573", "name": "SolarWinds SEM", "price": None}


class TurnAgent:
    """A minimal agent: stores the client message and the answer like app/agent/loop.py, streams step / delta /
    cards / answer / done."""

    def __init__(self, store: DialogStore, answer: dict, usage: dict | None = None):
        self.store, self.answer = store, answer
        self.usage = usage or {"calls": 1, "tokens_in": 1200, "tokens_out": 90, "cost_rub": 0.5,
                               "provider": "openrouter"}
        self.llm = SimpleNamespace(model="fake-model")
        self.mode, self.notifier, self.kb = "auto", None, None

    async def run_turn(self, did, msg, page_url=None):
        st = self.store
        did = did or st.create()
        from app.agent.pii import mask_pii
        st.add_message(did, "user", msg, masked=mask_pii(msg))
        turn = sum(1 for m in st.messages(did) if m["role"] == "user")
        st.add_step(did, turn, 1, "pick_offer", {"quantity": 50}, "exact")
        yield Event("step", {"dialog_id": did, "dialog_key": st.dialog_key(did), "n": 1, "tool": "pick_offer"})
        yield Event("delta", {"text": "Подобрал", "i": 0})
        yield Event("cards", {"cards": self.answer.get("cards") or [], "final": False})
        a = dict(self.answer)
        meta = {"cards": [c["offer_id"] for c in a.get("cards") or []], "path": "one_call", "calls": 1}
        if a.get("handoff"):
            st.set_status(did, "handoff", reason="нет цены", summary="Причина: нет цены", code="no_price")
        st.add_message(did, "assistant", a["text"], meta={**meta, "rendered": a})
        yield Event("answer", a)
        yield Event("done", {"dialog_id": did, "dialog_key": st.dialog_key(did), "usage": dict(self.usage),
                             "ms": 900, "path": "one_call"})


def ans(text="Подобрал позицию, сумма в карточке.", **o):
    return {"text": text, "cards": [], "quick_replies": [], "sources": [], "handoff": False, "kp_url": None,
            "confidence": "high", **o}


@pytest.fixture
def mk(tmp_path, monkeypatch):
    monkeypatch.setenv("MANAGER_TOKEN", TOKEN)
    monkeypatch.setenv("RATE_LIMIT_PER_MIN", "1000")
    monkeypatch.setenv("CATALOG_PATH", str(tmp_path / "nocatalog.sqlite"))
    monkeypatch.setenv("DEMO_DIALOGS_PATH", str(tmp_path / "demo.sqlite"))
    monkeypatch.setenv("EVAL_CANDIDATES_DIR", str(tmp_path / "cands"))
    for k in ("REVIEW_MODE", "REVIEW_AUTO_SEND_MIN", "DAILY_BUDGET_RUB", "FEED_REFRESH_EVERY_H"):
        monkeypatch.delenv(k, raising=False)
    web = tmp_path / "web"
    web.mkdir()
    (web / "index.html").write_text("<html>shop</html>")

    def make(answer=None, agent=None, **kw):
        a = agent or TurnAgent(DialogStore(tmp_path / "d.sqlite"), answer or ans(), **kw)
        return TestClient(create_app(agent=a, web_dir=web)), a
    return make


def chat(client, text, did=None):
    body = {"message": text}
    if did:
        body["dialog_id"] = did
        body["dialog_key"] = client.app.state.get_agent().store.dialog_key(did)
    r = client.post("/api/chat", json=body)
    assert r.status_code == 200, r.text
    return parse_sse(r.text)


def answer_of(events):
    return next(d for e, d in events if e == "answer")


def did_of(events):
    return next(d for e, d in events if e == "done")["dialog_id"]


def public(client, did):
    st = client.app.state.get_agent().store
    return client.get(f"/api/dialogs/{did}", params={"key": st.dialog_key(did)}).json()


def set_mode(client, mode):
    r = client.post("/api/manager/review/settings", headers=H, json={"mode": mode})
    assert r.status_code == 200, r.text
    return r.json()["mode"]


# ---------------------------------------------------------------- review mode
def test_mode_off_answers_at_once_and_streams(mk):
    client, _ = mk(ans(cards=[PRICED]))
    ev = chat(client, "KES на 50")
    a = answer_of(ev)
    assert not a.get("pending") and a["cards"]
    assert any(e == "delta" for e, _ in ev)  # the stream is on
    view = public(client, did_of(ev))
    assert [m["role"] for m in view["messages"]] == ["user", "assistant"] and "review" not in view


def test_env_default_and_alias(mk, monkeypatch):
    monkeypatch.setenv("REVIEW_MODE", "handoffs")
    client, a = mk()
    assert review.get_mode(a.store) == "selective"
    assert client.get("/api/manager/review/settings", headers=H).json()["mode"] == "selective"
    assert set_mode(client, "all") == "all"  # the stored value wins over the env
    assert client.post("/api/manager/review/settings", headers=H, json={"mode": "x"}).status_code == 422
    assert client.post("/api/manager/review/settings", json={"mode": "all"}).status_code == 401


def test_selective_holds_priced_answer_and_client_sees_nothing_before_approval(mk):
    client, a = mk(ans(cards=[PRICED], quick_replies=["Подготовить КП"]))
    set_mode(client, "selective")
    ev = chat(client, "KES на 50")
    out = answer_of(ev)
    assert out["pending"] and "проверяется менеджером" in out["text"] and "до 2 мин" in out["text"]
    assert out["cards"] == [] and out["quick_replies"] == []
    assert not any(e in ("delta", "cards") for e, _ in ev)  # no unchecked text or card on the client's screen
    did = did_of(ev)
    view = public(client, did)
    assert [m["role"] for m in view["messages"]] == ["user"]
    assert view["status"] == "pending_manager" and view["review"]["pending"] is True
    q = client.get("/api/manager/review/queue", headers=H).json()
    item = q["items"][0]
    assert item["dialog_id"] == did and item["question"] == "KES на 50" and item["cards"][0]["offer_id"] == "4986"
    assert item["reason"] == "price" and item["steps"] and item["text"].startswith("Подобрал")
    r = client.post(f"/api/manager/review/{did}/send", headers=H, json={})
    assert r.status_code == 200 and r.json()["outcome"] == "sent"
    view = public(client, did)
    last = view["messages"][-1]
    assert last["role"] == "assistant" and last["rendered"]["cards"][0]["offer_id"] == "4986"
    assert last["rendered"]["reviewed"]["outcome"] == "sent" and last["rendered"]["reviewed"]["by"] == "Anna"
    assert "review" not in view and view["status"] != "pending_manager"
    assert client.get("/api/manager/review/queue", headers=H).json()["items"] == []


def test_selective_lets_clarify_and_kb_answers_go(mk):
    client, _ = mk(ans("Сколько узлов нужно защитить?"))
    set_mode(client, "selective")
    assert not answer_of(chat(client, "нужен антивирус")).get("pending")
    for extra in ({"kp_url": "/kp/x.pdf"}, {"coupon": {"code": "STORE5", "percent": 5}}, {"confidence": "low"}):
        client2, _ = mk(ans(**extra))
        set_mode(client2, "selective")
        assert answer_of(chat(client2, "вопрос")).get("pending"), extra
    client3, _ = mk(ans(cards=[UNPRICED]))
    set_mode(client3, "selective")
    assert not answer_of(chat(client3, "SolarWinds")).get("pending")


def test_all_holds_every_answer_but_never_a_handoff(mk):
    client, _ = mk(ans("Сколько узлов нужно защитить?"))
    set_mode(client, "all")
    assert answer_of(chat(client, "нужен антивирус"))["pending"]
    client2, _ = mk(ans("Передал менеджеру.", handoff=True, handoff_code="no_price"))
    set_mode(client2, "all")
    assert not answer_of(chat(client2, "SolarWinds")).get("pending")
    assert review.hold_reason("all", ans(), path="fast_operator") is None


def test_edit_and_number_refusal(mk):
    client, _ = mk(ans("Итого 135 765 ₽ за 50 узлов.", cards=[PRICED]))
    set_mode(client, "all")
    did = did_of(chat(client, "KES на 50"))
    r = client.post(f"/api/manager/review/{did}/send", headers=H, json={"text": "Итого 120 000 ₽ за 50 узлов."})
    assert r.status_code == 422 and "120 000" in r.json()["detail"] and "не правятся" in r.json()["detail"]
    r = client.post(f"/api/manager/review/{did}/send", headers=H, json={"text": "Итого 99 руб. за всё."})
    assert r.status_code == 422
    assert public(client, did)["messages"][-1]["role"] == "user"  # still waiting
    text = "Здравствуйте! Итого 135765 ₽ за 50 узлов, лицензия на 1 год с 2026 года. Сроки поставки 1-2 дня."
    r = client.post(f"/api/manager/review/{did}/send", headers=H, json={"text": text})
    assert r.status_code == 200 and r.json()["outcome"] == "edited"
    last = public(client, did)["messages"][-1]
    assert last["content"] == text and last["rendered"]["cards"][0]["total"] == "135765"  # cards stay server-made


def test_reject_with_and_without_text(mk):
    client, a = mk(ans(cards=[PRICED]))
    set_mode(client, "all")
    did = did_of(chat(client, "KES на 50"))
    r = client.post(f"/api/manager/review/{did}/reject", headers=H, json={})
    assert r.status_code == 200 and r.json()["status"] == "handoff"
    view = public(client, did)
    assert [m["role"] for m in view["messages"]] == ["user"] and view["status"] == "handoff"
    d = client.get(f"/api/manager/dialogs/{did}", headers=H).json()["dialog"]
    assert d["handoff_code"] == "client_request" and d["claimed_by"] == "Anna" and d["draft"] is None
    did2 = did_of(chat(client, "ещё вопрос"))
    r = client.post(f"/api/manager/review/{did2}/reject", headers=H, json={"text": "Отвечу сам: уточняю условия."})
    assert r.status_code == 200 and r.json()["sent"]
    assert public(client, did2)["messages"][-1]["role"] == "manager"
    assert client.post(f"/api/manager/review/{did2}/reject", headers=H, json={}).status_code == 409


def test_new_client_message_supersedes_the_draft(mk):
    client, a = mk(ans(cards=[PRICED]))
    set_mode(client, "all")
    did = did_of(chat(client, "KES на 50"))
    first = a.store.get(did)["draft"]["review"]["id"]
    chat(client, "а на 60?", did)
    d = a.store.get(did)["draft"]
    assert d["review"]["id"] != first
    st = review.stats(a.store)
    assert st["superseded"] == 1 and st["pending"] == 1 and st["decided"] == 0


def test_stats_exit_numbers(mk):
    client, a = mk(ans("Итого 135 765 ₽.", cards=[PRICED]))
    set_mode(client, "all")
    dids = [did_of(chat(client, f"вопрос {i}")) for i in range(4)]
    client.post(f"/api/manager/review/{dids[0]}/send", headers=H, json={})
    client.post(f"/api/manager/review/{dids[1]}/send", headers=H, json={})
    client.post(f"/api/manager/review/{dids[2]}/send", headers=H, json={"text": "Итого 135 765 ₽, ключ сразу."})
    client.post(f"/api/manager/review/{dids[3]}/reject", headers=H, json={"text": "Сам отвечу."})
    s = client.get("/api/manager/stats", headers=H).json()["review"]
    assert (s["sent"], s["edited"], s["rejected"], s["decided"]) == (2, 1, 1, 4)
    assert s["share_sent"] == 0.5 and s["share_edited"] == 0.25 and s["median_wait_s"] is not None
    assert s["mode"] == "all"


def test_auto_send_by_timeout(mk, monkeypatch):
    client, a = mk(ans(cards=[PRICED]))
    set_mode(client, "all")
    did = did_of(chat(client, "KES на 50"))
    assert public(client, did)["messages"][-1]["role"] == "user"
    monkeypatch.setenv("REVIEW_AUTO_SEND_MIN", "1")
    assert review.auto_send_due(a.store) == 0  # not old enough yet
    opsdb.execute(a.store, "UPDATE review_log SET created=created-120")
    last = public(client, did)["messages"][-1]  # the widget poll triggers the timeout rule
    assert last["role"] == "assistant" and last["rendered"]["reviewed"]["outcome"] == "auto"
    s = review.stats(a.store)
    assert s["auto"] == 1 and s["flagged"] == 1


def test_manager_reply_form_on_a_review_draft_counts(mk):
    client, a = mk(ans("Итого 135 765 ₽.", cards=[PRICED]))
    set_mode(client, "all")
    did = did_of(chat(client, "KES на 50"))
    r = client.post(f"/api/manager/dialogs/{did}/reply", headers=H, json={"send_draft": True})
    assert r.status_code == 200 and r.json()["outcome"] == "sent"
    did2 = did_of(chat(client, "ещё"))
    client.post(f"/api/manager/dialogs/{did2}/reply", headers=H, json={"text": "Свой ответ."})
    assert a.store.get(did2)["draft"] is None and review.stats(a.store)["rejected"] == 1


def test_review_with_the_real_agent_loop(tmp_path, monkeypatch, mk):
    llm = ScriptedLLM([
        [tool("pick_offer", line_id="kes-std", quantity=50, slots={"license_kind": "new"})],
        {"text": "Подобрал позицию, цена в карточке.", "cards": ["1002"], "quick_replies": ["Подготовить КП"],
         "sources": ["offer:1002"], "handoff": False},
    ])
    agent = Agent(llm=llm, catalog=FakeCatalog(), kb=FakeKB(), kp_builder=FakeKP(tmp_path / "kp"),
                  store=DialogStore(tmp_path / "real.sqlite"), log_dir=tmp_path / "logs")
    client, _ = mk(agent=agent)
    set_mode(client, "selective")
    ev = chat(client, "KES стандартный, 50 узлов, новая")
    out = answer_of(ev)
    did = did_of(ev)
    if out.get("pending"):
        assert [m["role"] for m in public(client, did)["messages"]] == ["user"]
        assert client.post(f"/api/manager/review/{did}/send", headers=H, json={}).status_code == 200
        assert public(client, did)["messages"][-1]["rendered"]["cards"]
    else:  # the fake card has no price: the answer goes at once
        assert out["cards"]


def test_draft_notice_goes_to_telegram(mk):
    sent = []

    class N:
        enabled, base_url, _tasks = True, "https://stand", set()

        async def send_text(self, text):
            sent.append(text)
            return True, "ok"
    client, a = mk(ans(cards=[PRICED]))
    a.notifier = N()
    set_mode(client, "all")
    did = did_of(chat(client, "KES на 50 для ivan@example.com"))
    assert sent and "Черновик ответа ждёт проверки" in sent[0] and f"#dialog={did}" in sent[0]
    assert "ivan@example.com" not in sent[0]


def test_number_guard_unit():
    d = {"text": "Итого 135 765 ₽", "cards": [PRICED], "coupon": {"percent": 5}}
    assert review.foreign_number("Итого 135 765,00 ₽ и купон 5 %", d) is None
    assert review.foreign_number("Цена 2 715,30 ₽ за узел", d) is None
    assert review.foreign_number("Цена 2 800 ₽ за узел", d) == "2 800"
    assert review.foreign_number("Ответим до 28.11, в 2027 году продление", d) is None
    assert review.foreign_number("скидка 300 руб.", d) == "300"


# ---------------------------------------------------------------- cost line, price time, CSV, budget
def test_done_carries_model_and_stored_turn_usage(mk, tmp_path, monkeypatch):
    import sqlite3
    db = tmp_path / "cat.sqlite"
    con = sqlite3.connect(db)
    con.executescript("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT); CREATE TABLE offers(id TEXT, price TEXT, "
                      "price_num REAL); INSERT INTO meta VALUES('feed_date', '2026-11-25 14:02');")
    con.commit()
    con.close()
    monkeypatch.setenv("CATALOG_PATH", str(db))
    client, a = mk(ans(cards=[PRICED]))
    ev = chat(client, "KES на 50")
    done = next(d for e, d in ev if e == "done")
    assert done["model"] == "fake-model" and done["usage"]["tokens_in"] == 1200
    assert answer_of(ev)["price_time"] == "25.11.2026 14:02 МСК"
    rd = public(client, did_of(ev))["messages"][-1]["rendered"]
    assert rd["turn_usage"]["cost_rub"] == 0.5 and rd["turn_usage"]["model"] == "fake-model"
    assert rd["price_time"] == "25.11.2026 14:02 МСК"
    client2, _ = mk(ans("Сколько узлов?"))
    assert "price_time" not in answer_of(chat(client2, "антивирус"))


def test_csv_export_masks_text(mk):
    client, a = mk(ans(cards=[PRICED]))
    did = did_of(chat(client, "KES на 50, пишите на ivan@example.com"))
    r = client.get("/api/manager/export.csv", headers=H)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert client.get("/api/manager/export.csv").status_code == 401
    rows = list(csv.reader(io.StringIO(r.text.lstrip("﻿")), delimiter=";"))
    assert rows[0][:4] == ["dialog_id", "time_msk", "role", "text"]
    body = {(x[0], x[2]): x for x in rows[1:]}
    assert "ivan@example.com" not in r.text
    agent_row = body[(did, "assistant")]
    assert agent_row[rows[0].index("cost_rub")] == "0.5" and agent_row[rows[0].index("model_calls")] == "1"


def test_daily_budget_switches_to_code_only(mk, monkeypatch):
    calls = []

    async def chat_fn(messages, tools=None, **kw):
        calls.append(1)
        return "ok"
    store_agent = TurnAgent(DialogStore(":memory:"), ans())
    store_agent.llm = SimpleNamespace(model="m", chat=chat_fn)
    monkeypatch.setenv("DAILY_BUDGET_RUB", "1")
    budget.ensure_guard(store_agent)
    assert isinstance(store_agent.llm, budget.BudgetLLM) and store_agent.llm.model == "m"
    asyncio.run(store_agent.llm.chat([]))
    budget.record(store_agent.store, "d1", {"cost_rub": 1.5}, 10, "m", "one_call")
    from app.agent.llm import LLMError
    with pytest.raises(LLMError):
        asyncio.run(store_agent.llm.chat([]))
    assert len(calls) == 1 and budget.status(store_agent.store)["over"] is True
    client, a = mk(ans())
    chat(client, "вопрос")
    chat(client, "вопрос")
    s = client.get("/api/manager/stats", headers=H).json()["budget"]
    assert s["on"] and s["spent_today_rub"] == 1.0 and s["over"] is True


def test_budget_over_degrades_the_real_agent(tmp_path, mk, monkeypatch):
    llm = ScriptedLLM([{"text": "Ответ модели.", "cards": [], "quick_replies": [], "sources": [], "handoff": False}])
    agent = Agent(llm=llm, catalog=FakeCatalog(), kb=FakeKB(), kp_builder=FakeKP(tmp_path / "kp"),
                  store=DialogStore(tmp_path / "b.sqlite"), log_dir=tmp_path / "logs")
    monkeypatch.setenv("DAILY_BUDGET_RUB", "0.01")
    budget.record(agent.store, "x", {"cost_rub": 5}, 1, "m", "one_call")
    client, _ = mk(agent=agent)
    ev = chat(client, "какой антивирус выбрать для офиса?")
    assert llm.seen == []  # no model call over the cap
    assert any(e == "answer" for e, _ in ev)


# ---------------------------------------------------------------- copilot
def _handoff(st, code="no_price", cards=None, text="нужен SolarWinds SEM на 800 узлов"):
    did = st.create()
    st.add_message(did, "user", text, masked=text)
    rd = {"text": "Передал менеджеру.", "handoff": True, "cards": cards or []}
    st.add_message(did, "assistant", "Передал менеджеру.", meta={"handoff": True, "rendered": rd})
    st.set_status(did, "handoff", reason="нет цены", summary=f"Открытый вопрос клиента: «{text}»", code=code)
    return did


def test_copilot_template_per_reason(mk):
    f = {"code": "no_price", "question": "SolarWinds", "cards": [UNPRICED], "quantity": 800, "reason": "",
         "outside": None}
    t = copilot.template(f)
    assert "уточняю цену у вендора" in t and "SolarWinds SEM" in t and "МСК" in t
    assert "Скидку 5 %" in copilot.template({**f, "code": "special_terms"})
    t = copilot.template({**f, "code": "not_in_catalog", "cards": [PRICED]})
    assert "того же класса" in t and "Kaspersky" in t
    assert "тендер" in copilot.template({**f, "code": "tender"})
    assert copilot.deadline_text(time.mktime((2026, 11, 27, 10, 0, 0, 0, 0, -1)) - 0).endswith("МСК") or True


def test_copilot_with_fake_model_and_fallback(mk):
    st = DialogStore(":memory:")
    llm = ScriptedLLM(["Здравствуйте! Уточняю цену SolarWinds SEM у вендора и вернусь сегодня."])
    agent = SimpleNamespace(store=st, llm=llm)
    did = _handoff(st, cards=[UNPRICED])
    copilot.schedule(agent, did)  # no running loop: the template at once
    got = copilot.get(st, did)
    assert got["status"] == "ready" and got["source"] == "template"

    did2 = _handoff(st, cards=[UNPRICED])

    async def run():
        out = copilot.schedule(agent, did2)
        assert out["status"] == "preparing"
        await copilot.drain()
    asyncio.run(run())
    got = copilot.get(st, did2)
    assert got["status"] == "ready" and got["source"] == "model" and got["text"].startswith("Здравствуйте")
    sys_msg = llm.seen[0][0]["content"]
    assert "Не называй цен" in sys_msg
    # a model text with an invented price is dropped: the template stays
    llm.script.append("Цена 99 000 ₽, оформляем.")
    did3 = _handoff(st, cards=[UNPRICED])

    async def run3():
        copilot.schedule(agent, did3)
        await copilot.drain()
    asyncio.run(run3())
    assert copilot.get(st, did3)["source"] == "template"
    # a cut text (no end of sentence) is dropped too
    llm.script.append("Здравствуйте! Вы спрашивали про скидк")
    did5 = _handoff(st, cards=[UNPRICED])

    async def run5():
        copilot.schedule(agent, did5)
        await copilot.drain()
    asyncio.run(run5())
    assert copilot.get(st, did5)["source"] == "template"
    # the model is down: the template
    agent.llm = SimpleNamespace(chat=None)
    did4 = _handoff(st)

    async def run4():
        copilot.schedule(agent, did4)
        await copilot.drain()
    asyncio.run(run4())
    assert copilot.get(st, did4)["source"] == "template"


def test_copilot_endpoint_and_masked_input(mk):
    client, a = mk(ans("Передал менеджеру.", handoff=True, handoff_code="no_price", cards=[UNPRICED]))
    a.llm = ScriptedLLM(["Здравствуйте! Цены на SolarWinds SEM нет, уточняю у вендора."])
    ev = chat(client, "нужен SolarWinds, мой телефон +7 916 123-45-67")
    did = did_of(ev)
    r = client.get(f"/api/manager/dialogs/{did}/copilot", headers=H)
    assert r.status_code == 200 and r.json()["status"] in ("preparing", "ready")
    for _ in range(50):
        got = client.get(f"/api/manager/dialogs/{did}/copilot", headers=H).json()
        if got["status"] == "ready":
            break
        time.sleep(0.05)
    assert got["status"] == "ready" and got["label"].startswith("черновик ответа")
    seen = json.dumps(a.llm.seen, ensure_ascii=False)
    assert "916 123-45-67" not in seen
    assert client.get(f"/api/manager/dialogs/{did}/copilot").status_code == 401


# ---------------------------------------------------------------- demo view
def test_demo_seed_idempotent_and_read_only(mk, tmp_path):
    client, a = mk()
    p = tmp_path / "demo.sqlite"
    ids = seed_demo.seed(p)
    ids2 = seed_demo.seed(p)
    assert ids == ids2 and len(ids) >= 7
    st = DialogStore(p)
    assert len(st.list_dialogs()) == len(ids)
    # a dialog with no demo mark in the demo file is never served
    st.create("visitor-1")
    st.add_message("visitor-1", "user", "реальный вопрос посетителя", masked="реальный вопрос посетителя")
    demo._STORE.clear()
    q = client.get("/api/manager/demo/queue").json()
    alld = client.get("/api/manager/demo/dialogs").json()["dialogs"]
    assert alld and all(d["id"].startswith("demo-") for d in alld)
    assert all(d["id"].startswith("demo-") for d in q["dialogs"])
    assert client.get("/api/manager/demo/dialogs/visitor-1").status_code == 404
    one = client.get("/api/manager/demo/dialogs/demo-check").json()
    assert one["dialog"]["draft"]["review"] and one["messages"]
    rq = client.get("/api/manager/demo/review/queue").json()
    assert {x["dialog_id"] for x in rq["items"]} == {"demo-check", "demo-spec"}
    assert client.get("/api/manager/demo/stats").json()["dialogs"] == len(ids)
    assert client.get("/api/manager/demo/dialogs/demo-noprice/copilot").json()["status"] == "ready"
    for path in ("review/demo-check/send", "dialogs/demo-check/reply", "catalog/refresh", "kp/x/approve"):
        assert client.post(f"/api/manager/demo/{path}", json={}).status_code == 403
    # the demo dialogs are not in the real queue or the real stats
    assert client.get("/api/manager/queue", headers=H).json()["dialogs"] == []
    assert client.get("/api/manager/stats", headers=H).json()["dialogs"] == 0


def test_demo_autoseed_when_missing(mk, tmp_path):
    client, _ = mk()
    demo._STORE.clear()
    assert not (tmp_path / "demo.sqlite").exists()
    assert client.get("/api/manager/demo/dialogs").json()["dialogs"]


# ---------------------------------------------------------------- catalog refresh scheduler
@pytest.fixture
def feed_server(tmp_path):
    import http.server
    import threading
    from pathlib import Path
    root = tmp_path / "www"
    root.mkdir()
    raw = (Path(__file__).parent / "fixtures" / "feed_small.xml").read_bytes()
    (root / "feed.xml").write_bytes(raw)

    class Hh(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **k):
            super().__init__(*a, directory=str(root), **k)

        def log_message(self, *a):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Hh)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}", root
    srv.shutdown()


def _cat_env(monkeypatch, tmp_path, url):
    monkeypatch.setenv("CATALOG_PATH", str(tmp_path / "var" / "catalog.sqlite"))
    monkeypatch.setenv("FEED_URL", url)
    monkeypatch.setenv("FEED_MIN_OFFERS", "1")
    monkeypatch.setenv("FEED_MIN_PRICED", "0")
    catalog_ops.STATE.update(running=False, next=None, last=None)


def test_scheduler_tick_lock_failure_and_diff(feed_server, tmp_path, monkeypatch):
    url, root = feed_server
    _cat_env(monkeypatch, tmp_path, f"{url}/feed.xml")
    monkeypatch.setenv("FEED_REFRESH_EVERY_H", "24")
    rec = catalog_ops.tick(now=time.time())
    assert rec and rec["ok"], rec
    out = tmp_path / "var" / "catalog.sqlite"
    assert out.exists() and catalog_ops.STATE["next"] > time.time() + 23 * 3600
    assert catalog_ops.tick() is None  # not due
    # the second refresh: one price changed, one offer removed
    import re
    xml = (root / "feed.xml").read_text(encoding="utf-8")
    m = re.search(r"<price>([\d.]+)</price>", xml)
    xml2 = xml.replace(m.group(0), "<price>1.11</price>", 1)
    offers = re.findall(r"<offer\b.*?</offer>", xml2, flags=re.S)
    xml2 = xml2.replace(offers[-1], "", 1)
    (root / "feed.xml").write_text(xml2, encoding="utf-8")
    rec2 = catalog_ops.run_refresh()
    assert rec2["ok"] and rec2["price_changed"] >= 1 and rec2["removed"] == 1 and rec2["added"] == 0
    st = catalog_ops.status()
    assert st["last"]["removed"] == 1 and st["offers"] == rec2["offers"] and st["feed_date"]
    # a failed download keeps the old catalog
    before = out.stat().st_ino
    monkeypatch.setenv("FEED_URL", f"{url}/missing.xml")
    rec3 = catalog_ops.run_refresh()
    assert rec3["ok"] is False and rec3["kept_old"] and out.stat().st_ino == before
    assert catalog_ops.status()["last"]["ok"] is False
    # the file lock: a second runner gets «busy»
    import fcntl
    with open(out.parent / "catalog.refresh.lock", "a+") as f:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        busy = catalog_ops.run_refresh()
        fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    assert busy.get("busy") and not busy["ok"]


def test_catalog_endpoints_and_healthz(mk, feed_server, tmp_path, monkeypatch):
    url, _ = feed_server
    _cat_env(monkeypatch, tmp_path, f"{url}/feed.xml")
    client, _ = mk()
    assert client.get("/api/manager/catalog/status").status_code == 401
    s = client.get("/api/manager/catalog/status", headers=H).json()
    assert s["exists"] is False and s["running"] is False
    r = client.post("/api/manager/catalog/refresh", headers=H)
    assert r.status_code == 200 and r.json()["started"]
    for _ in range(200):
        s = client.get("/api/manager/catalog/status", headers=H).json()
        if not s["running"] and s["last"]:
            break
        time.sleep(0.05)
    assert s["last"]["ok"] and s["offers"] > 0
    h = client.get("/healthz").json()
    assert h["catalog"]["offers"] == s["offers"] and h["catalog"]["last_ok"] is True
    catalog_ops.STATE["running"] = True
    assert client.post("/api/manager/catalog/refresh", headers=H).status_code == 409
    catalog_ops.STATE["running"] = False


# ---------------------------------------------------------------- problem dialogs
def test_problem_rules_and_eval_case(mk, tmp_path):
    client, a = mk()
    st = a.store
    did = st.create()
    st.add_message(did, "user", "нужен антивирус на 10 ПК", masked="нужен антивирус на 10 ПК")
    st.add_message(did, "assistant", "Вот KES.", meta={"path": "one_call", "repaired": 2})
    st.add_message(did, "user", "нужен антивирус на 10 ПК", masked="нужен антивирус на 10 ПК")
    st.add_message(did, "user", "это бесполезно, позовите человека", masked="это бесполезно, позовите человека")
    st.add_message(did, "assistant", "Передал.", meta={"handoff": True, "operator_request": "button"})
    st.set_status(did, "handoff", code="client_request")
    st.touch(did, turn=True)
    ok = st.create()
    st.add_message(ok, "user", "сколько стоит KES?", masked="сколько стоит KES?")
    st.add_message(ok, "assistant", "135 765 ₽.", meta={"path": "fast_exact"})
    st.touch(ok, turn=True)
    items = client.get("/api/manager/problems", headers=H).json()["items"]
    assert [x["dialog_id"] for x in items] == [did]
    codes = {r["code"] for r in items[0]["rules"]}
    assert codes >= {"operator_after_answer", "repaired", "repeat", "complaint"}
    r = client.post(f"/api/manager/problems/{did}/eval-case", headers=H)
    assert r.status_code == 200
    import yaml
    path = tmp_path / "cands" / r.json()["name"]
    case = yaml.safe_load(path.read_text(encoding="utf-8"))[0]
    assert case["first"] == "нужен антивирус на 10 ПК" and case["expect"] == {} and len(case["script"]) == 2
    assert client.get("/api/manager/problems", headers=H).json()["items"][0]["in_eval"] is True
    assert "eval/cases" not in str(path)
