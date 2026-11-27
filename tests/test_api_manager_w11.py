"""Manager screen, wave 11: dialog states by code (waiting → in work → answered by the manager → client replied →
closed by the manager; closed by the agent only with no hand-off), the claim that expires after 30 min, the open
question of the summary that follows the dialog, the live state counts, the public offer facts of the demo page."""
import time

import pytest
from fastapi.testclient import TestClient

from app.agent.loop import Agent
from app.agent.memory import DialogStore
from app.api.main import create_app
from tests.fakes import FakeCatalog, FakeKB, FakeKP, ScriptedLLM
from tests.test_api_manager_w8 import H, TOKEN, handoff_dialog


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("MANAGER_TOKEN", TOKEN)
    monkeypatch.setenv("DEMO_AUTOSEED", "0")
    monkeypatch.setenv("DEMO_DIALOGS_PATH", str(tmp_path / "demo.sqlite"))
    agent = Agent(llm=ScriptedLLM([]), catalog=FakeCatalog(), kb=FakeKB(), kp_builder=FakeKP(tmp_path / "kp"),
                  store=DialogStore(tmp_path / "d.sqlite"), log_dir=tmp_path / "logs")
    web = tmp_path / "web"
    web.mkdir()
    (web / "index.html").write_text("<html>shop</html>")
    return TestClient(create_app(agent=agent, web_dir=web)), agent.store


def row(client, did):
    return [x for x in client.get("/api/manager/dialogs", headers=H).json()["dialogs"] if x["id"] == did][0]


def queue_ids(client):
    return [x["id"] for x in client.get("/api/manager/queue", headers=H).json()["dialogs"]]


def later(st, did, sec):
    """Move all messages of the dialog `sec` seconds into the past (so a new message is clearly later)."""
    with st.lock:
        st.db.execute("UPDATE messages SET ts=ts-? WHERE dialog_id=?", (sec, did))
        st.db.commit()


def test_full_state_chain(setup):
    client, st = setup
    did = handoff_dialog(st, ["нужна цена на лицензии"])
    assert row(client, did)["mgr_state"] == "waiting" and row(client, did)["mgr_state_ru"] == "ждёт менеджера"
    assert did in queue_ids(client)
    client.post(f"/api/manager/dialogs/{did}/claim", headers=H, json={"name": "Анна"})
    r = row(client, did)
    assert r["mgr_state"] == "in_work" and r["mgr_state_ru"] == "в работе у Анна"
    later(st, did, 5)
    assert client.post(f"/api/manager/dialogs/{did}/reply", headers=H, json={"text": "Цена 1000 ₽"}).status_code == 200
    r = row(client, did)
    assert r["mgr_state"] == "answered_by_manager" and r["mgr_state_ru"] == "отвечено менеджером"
    assert did not in queue_ids(client)
    later(st, did, 5)
    st.add_message(did, "user", "а со скидкой?", masked="а со скидкой?")
    r = row(client, did)
    assert r["mgr_state"] == "client_replied" and r["wait_since"]
    assert did in queue_ids(client)  # back up in the queue
    later(st, did, 5)
    r = client.post(f"/api/manager/dialogs/{did}/close", headers=H, json={"name": "Анна", "outcome": "sale"})
    assert r.status_code == 200
    r = row(client, did)
    assert r["mgr_state"] == "closed_by_manager" and r["mgr_state_ru"] == "закрыт менеджером: продажа"
    assert r["claimed_by"] is None and did not in queue_ids(client)
    # a client message after the close reopens it
    st.add_message(did, "user", "ещё вопрос по ключу", masked="ещё вопрос по ключу")
    assert row(client, did)["mgr_state"] == "client_replied"


def test_closed_by_agent_only_with_no_handoff(setup):
    client, st = setup
    did = st.create()
    st.add_message(did, "user", "сколько стоит офис?", masked="сколько стоит офис?")
    st.add_message(did, "assistant", "Вот варианты.", meta={"rendered": {"text": "Вот варианты."}})
    assert row(client, did)["mgr_state"] == "closed_by_agent"
    h = handoff_dialog(st, ["тендер на 300 мест"], code="tender")
    st.set_status(h, "open")  # the hand-off happened, no manager reply: never «закрыт агентом»
    assert row(client, h)["mgr_state"] == "handoff_unanswered"


def test_close_validates_outcome_and_live_claim(setup):
    client, st = setup
    did = handoff_dialog(st, ["вопрос про отсрочку"])
    assert client.post(f"/api/manager/dialogs/{did}/close", headers=H, json={"name": "А", "outcome": "x"}).status_code == 422
    client.post(f"/api/manager/dialogs/{did}/claim", headers=H, json={"name": "Анна"})
    r = client.post(f"/api/manager/dialogs/{did}/close", headers=H, json={"name": "Борис"})
    assert r.status_code == 409 and "Анна" in r.json()["detail"]
    r = client.post(f"/api/manager/dialogs/{did}/close", headers=H, json={"name": "Анна"})
    assert r.status_code == 200 and row(client, did)["mgr_state_ru"] == "закрыт менеджером"
    assert client.post("/api/manager/dialogs/nope/close", headers=H, json={"name": "Анна"}).status_code == 404


def test_stats_count_states(setup):
    client, st = setup
    a = handoff_dialog(st, ["вопрос один про цену"])
    b = handoff_dialog(st, ["вопрос два про цену"])
    client.post(f"/api/manager/dialogs/{b}/reply", headers=H, json={"text": "ответ"})
    s = client.get("/api/manager/stats", headers=H).json()
    assert s["mgr_states"]["waiting"] == 1 and s["mgr_states"]["answered_by_manager"] == 1
    assert s["answered_by_manager"] == 1 and a


def test_claim_expires_after_30_minutes(setup, monkeypatch):
    client, st = setup
    did = handoff_dialog(st, ["нужна помощь с лицензией"])
    client.post(f"/api/manager/dialogs/{did}/claim", headers=H, json={"name": "Елена (жюри)"})
    # fresh claim: another manager gets 409
    assert client.post(f"/api/manager/dialogs/{did}/claim", headers=H, json={"name": "Анна"}).status_code == 409
    with st.lock:
        st.db.execute("UPDATE manager_claims SET claimed_at=? WHERE dialog_id=?", (time.time() - 31 * 60, did))
        st.db.commit()
    r = row(client, did)
    assert r["claim_expired"] is True and r["mgr_state"] == "waiting" and r["claimed_by"] == "Елена (жюри)"
    r = client.post(f"/api/manager/dialogs/{did}/claim", headers=H, json={"name": "Анна"})
    assert r.status_code == 200 and r.json()["claimed_by"] == "Анна" and r.json()["took_over_from"] == "Елена (жюри)"
    r = row(client, did)
    assert r["claim_expired"] is False and r["mgr_state_ru"] == "в работе у Анна"


def test_claim_does_not_expire_with_a_recent_manager_message(setup):
    client, st = setup
    did = handoff_dialog(st, ["вопрос по продлению"])
    client.post(f"/api/manager/dialogs/{did}/claim", headers=H, json={"name": "Анна"})
    with st.lock:
        st.db.execute("UPDATE manager_claims SET claimed_at=? WHERE dialog_id=?", (time.time() - 40 * 60, did))
        st.db.commit()
    st.add_message(did, "manager", "смотрю, минуту")
    assert row(client, did)["claim_expired"] is False
    assert client.post(f"/api/manager/dialogs/{did}/claim", headers=H, json={"name": "Борис"}).status_code == 409


def test_open_question_follows_the_dialog(setup):
    client, st = setup
    summary = "Причина: нет цены\nОткрытый вопрос клиента: «сколько стоит Dr.Web на 20 ПК?»"
    did = handoff_dialog(st, ["сколько стоит Dr.Web на 20 ПК?"], summary=summary)
    hs = client.get(f"/api/manager/dialogs/{did}", headers=H).json()["dialog"]["handoff_summary"]
    assert "«сколько стоит Dr.Web на 20 ПК?»" in hs  # the hand-off message is not an answer
    client.post(f"/api/manager/dialogs/{did}/reply", headers=H, json={"text": "12 000 ₽ за год"})
    hs = client.get(f"/api/manager/dialogs/{did}", headers=H).json()["dialog"]["handoff_summary"]
    assert "Открытый вопрос клиента: открытых вопросов нет" in hs and "Dr.Web на 20" not in hs
    st.add_message(did, "user", "а на 25 ПК? мой телефон +7 916 123-45-67",
                   masked="а на 25 ПК? мой телефон [телефон]")
    hs = client.get(f"/api/manager/dialogs/{did}", headers=H).json()["dialog"]["handoff_summary"]
    assert "«а на 25 ПК? мой телефон [телефон]»" in hs and "916" not in hs


def test_open_question_stays_open_after_operator_button(setup):
    client, st = setup
    did = st.create()
    st.add_message(did, "user", "хочу продлить антивирус с отсрочкой", masked="хочу продлить антивирус с отсрочкой")
    st.add_message(did, "assistant", "Вот варианты.", meta={"rendered": {"text": "Вот варианты."}})
    st.add_message(did, "assistant", "Передал оператору.", meta={"handoff": True, "rendered": {"handoff": True}})
    st.set_status(did, "handoff", summary="Причина: клиент позвал оператора\nОткрытый вопрос клиента: «старый»",
                  code="client_request")
    hs = client.get(f"/api/manager/dialogs/{did}", headers=H).json()["dialog"]["handoff_summary"]
    assert "«хочу продлить антивирус с отсрочкой»" in hs and "«старый»" not in hs
    st.set_status(did, "open")
    st.add_message(did, "assistant", "Уточню: сколько компьютеров?", meta={"rendered": {"text": "x"}})
    hs = client.get(f"/api/manager/dialogs/{did}", headers=H).json()["dialog"]["handoff_summary"]
    assert "открытых вопросов нет" in hs


def test_public_offer_facts_for_the_demo_page(setup):
    client, st = setup
    from tests.fakes import OFFERS
    oid = next(iter(OFFERS))
    r = client.get(f"/api/manager/demo/offer/{oid}")
    assert r.status_code == 200 and r.json()["id"] == oid and "price" in r.json()
    assert client.get("/api/manager/demo/offer/nope-404").status_code == 404


def test_web_sections_and_strip():
    from pathlib import Path
    web = Path(__file__).resolve().parents[1] / "web"
    html = (web / "manager.html").read_text(encoding="utf-8")
    for s in ("Очередь", "Диалоги", "Знания и спрос", "Система"):
        assert f'data-section="' in html and s in html
    js = (web / "manager.js").read_text(encoding="utf-8")
    assert "Сейчас никто не ждёт. Новые обращения появятся здесь" in js and "Посмотреть показательные диалоги" in js
    assert "HASH_ALIAS" in js and "бронь истекла" in js and "Закрыть диалог" in js
    idx = (web / "index.html").read_text(encoding="utf-8")
    assert "25.11.2026" not in idx and "136&nbsp;040" not in idx and "3&nbsp;940,20" not in idx
