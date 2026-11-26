"""Manager screen, wave 8: claim / release of a waiting dialog, the waiting time since the hand-off, the queue
order, the search over the dialog list, the confidence label of a degraded hand-off, the summary fallback and the
knowledge base question."""
import pytest
from fastapi.testclient import TestClient

from app.agent.loop import Agent
from app.agent.memory import DialogStore
from app.api.main import create_app
from tests.fakes import FakeCatalog, FakeKB, FakeKP, ScriptedLLM

TOKEN = "t0k-manager"
H = {"X-Manager-Token": TOKEN}


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("MANAGER_TOKEN", TOKEN)
    agent = Agent(llm=ScriptedLLM([]), catalog=FakeCatalog(), kb=FakeKB(), kp_builder=FakeKP(tmp_path / "kp"),
                  store=DialogStore(tmp_path / "d.sqlite"), log_dir=tmp_path / "logs")
    web = tmp_path / "web"
    web.mkdir()
    (web / "index.html").write_text("<html>shop</html>")
    return TestClient(create_app(agent=agent, web_dir=web)), agent.store


def handoff_dialog(st, user_msgs, *, code="no_price", ts=None, summary=None, cards=None, confidence="high"):
    did = st.create()
    for t in user_msgs:
        st.add_message(did, "user", t, masked=t)
    rendered = {"text": "Передал менеджеру.", "handoff": True, "cards": cards or []}
    st.add_message(did, "assistant", "Передал менеджеру.", meta={"handoff": True, "handoff_code": code,
                                                                  "rendered": rendered})
    st.set_status(did, "handoff", reason="причина", summary=summary, code=code)
    st.set_confidence(did, confidence)
    if ts is not None:
        with st.lock:
            st.db.execute("UPDATE messages SET ts=? WHERE dialog_id=?", (ts, did))
            st.db.commit()
    return did


def queue_rows(client):
    return client.get("/api/manager/queue", headers=H).json()["dialogs"]


# ---------------------------------------------------------------- claim / release
def test_claim_conflict_release(setup):
    client, st = setup
    did = handoff_dialog(st, ["сколько стоит Windows 11 Pro?"])
    r = client.post(f"/api/manager/dialogs/{did}/claim", headers=H, json={"name": "Анна"})
    assert r.status_code == 200 and r.json()["claimed_by"] == "Анна" and r.json()["claimed_at"]
    row = [x for x in queue_rows(client) if x["id"] == did][0]
    assert row["claimed_by"] == "Анна" and row["claimed_at"]
    # the same manager again: fine
    assert client.post(f"/api/manager/dialogs/{did}/claim", headers=H, json={"name": "Анна"}).status_code == 200
    # another manager: 409 with the holder's name
    r = client.post(f"/api/manager/dialogs/{did}/claim", headers=H, json={"name": "Борис"})
    assert r.status_code == 409 and "Анна" in r.json()["detail"]
    # another manager may not release it either
    assert client.post(f"/api/manager/dialogs/{did}/release", headers=H, json={"name": "Борис"}).status_code == 409
    r = client.post(f"/api/manager/dialogs/{did}/release", headers=H, json={"name": "Анна"})
    assert r.status_code == 200
    row = [x for x in queue_rows(client) if x["id"] == did][0]
    assert row["claimed_by"] is None
    # now Борис can take it; the header X-Manager-Name works as the name too
    r = client.post(f"/api/manager/dialogs/{did}/claim", headers={**H, "X-Manager-Name": "Boris"})
    assert r.status_code == 200 and r.json()["claimed_by"] == "Boris"
    detail = client.get(f"/api/manager/dialogs/{did}", headers=H).json()
    assert detail["dialog"]["claimed_by"] == "Boris"


def test_claim_needs_a_name_token_and_dialog(setup):
    client, st = setup
    did = handoff_dialog(st, ["вопрос про лицензии"])
    assert client.post(f"/api/manager/dialogs/{did}/claim", headers=H, json={"name": "  "}).status_code == 422
    assert client.post(f"/api/manager/dialogs/{did}/claim", json={"name": "Анна"}).status_code == 401
    assert client.post("/api/manager/dialogs/nope/claim", headers=H, json={"name": "Анна"}).status_code == 404


def test_close_reply_releases_the_claim(setup):
    client, st = setup
    did = handoff_dialog(st, ["нужен счёт на оплату"])
    client.post(f"/api/manager/dialogs/{did}/claim", headers=H, json={"name": "Анна"})
    client.post(f"/api/manager/dialogs/{did}/reply", headers=H, json={"text": "Готово, счёт отправлен.", "close": True})
    row = [x for x in client.get("/api/manager/dialogs", headers=H).json()["dialogs"] if x["id"] == did][0]
    assert row["claimed_by"] is None


# ---------------------------------------------------------------- waiting time and order
def test_queue_oldest_first_with_handoff_time(setup):
    client, st = setup
    new = handoff_dialog(st, ["новый вопрос про цену"], ts=1_700_000_000.0)
    old = handoff_dialog(st, ["старый вопрос про цену"], ts=1_600_000_000.0)
    rows = queue_rows(client)
    ids = [r["id"] for r in rows]
    assert ids.index(old) < ids.index(new)
    by = {r["id"]: r for r in rows}
    assert by[old]["handoff_at"] == 1_600_000_000.0 and by[new]["handoff_at"] == 1_700_000_000.0


def test_handoff_time_restarts_after_a_manager_reply(setup):
    client, st = setup
    did = handoff_dialog(st, ["первый вопрос клиента"], ts=1_600_000_000.0)
    st.add_message(did, "manager", "Ответ менеджера")
    st.add_message(did, "user", "ещё вопрос", masked="ещё вопрос")
    st.add_message(did, "assistant", "Снова передал.", meta={"handoff": True})
    st.set_status(did, "handoff", code="special_terms")
    row = [x for x in queue_rows(client) if x["id"] == did][0]
    assert row["handoff_at"] > 1_600_000_000.0


# ---------------------------------------------------------------- search
def test_search_by_text_product_and_id_masked_only(setup):
    client, st = setup
    kas = handoff_dialog(st, ["Нужен Касперский на 50 ПК"])
    md = handoff_dialog(st, ["почтовый сервер"], cards=[{"offer_id": "19576", "name": "MDaemon Messaging Server"}])
    did = st.create()
    st.add_message(did, "user", "мой телефон +7 999 123-45-67", masked="мой телефон [тел]")

    def find(q):
        return [x["id"] for x in client.get("/api/manager/dialogs", headers=H, params={"q": q}).json()["dialogs"]]
    assert find("КАСПЕРСКИЙ") == [kas]
    assert find("mdaemon") == [md]
    assert find(kas[:8]) == [kas]
    assert find("999 123") == []          # the raw phone is not searchable
    assert find("[тел]") == [did]
    assert len(find("")) == 3


# ---------------------------------------------------------------- labels
@pytest.mark.parametrize("code", ["model_unavailable", "checker_fallback"])
def test_degraded_handoff_has_low_confidence(setup, code):
    client, st = setup
    did = handoff_dialog(st, ["сколько стоит Dr.Web?"], code=code, confidence="high")
    row = [x for x in queue_rows(client) if x["id"] == did][0]
    assert row["confidence"] == "low"
    assert client.get(f"/api/manager/dialogs/{did}", headers=H).json()["dialog"]["confidence"] == "low"


def test_summary_without_task_shows_the_first_client_message(setup):
    client, st = setup
    summ = "Причина: Нет цены.\nКлиенту нужно сейчас: задача не названа.\nОткрытый вопрос клиента: «да»."
    did = handoff_dialog(st, ["Нужен Kaspersky Endpoint Security на 50 ПК, звоните +7 999 123-45-67", "да"],
                         summary=summ)
    with st.lock:
        st.db.execute("UPDATE messages SET masked=NULL WHERE dialog_id=? AND role='user'", (did,))
        st.db.commit()
    s = client.get(f"/api/manager/dialogs/{did}", headers=H).json()["dialog"]["handoff_summary"]
    assert "задача не названа" not in s
    assert "Kaspersky Endpoint Security на 50 ПК" in s and "999" not in s


# ---------------------------------------------------------------- knowledge base question
def test_kb_question_skips_consent_phrases(setup):
    client, st = setup
    summ = "Причина: Особые условия.\nОткрытый вопрос клиента: «да, подготовьте КП»."
    did = handoff_dialog(st, ["можно ли оплатить счёт ООО картой физлица?", "да, подготовьте КП"], summary=summ,
                         code="special_terms")
    d = client.get(f"/api/manager/dialogs/{did}", headers=H).json()
    assert d["kb_question"] == "можно ли оплатить счёт ООО картой физлица?"
    # a short question is refused
    r = client.post(f"/api/manager/dialogs/{did}/reply", headers=H,
                    json={"text": "Нет, только со счёта организации.", "save_to_kb": True, "question": "да"})
    assert r.status_code == 422
    # no question: the suggestion is used, not the consent phrase
    r = client.post(f"/api/manager/dialogs/{did}/reply", headers=H,
                    json={"text": "Нет, только со счёта организации.", "save_to_kb": True, "author": "Анна"})
    assert r.status_code == 200
    items = client.get("/api/manager/kb", headers=H).json()["items"]
    assert items[0]["question"] == "можно ли оплатить счёт ООО картой физлица?"


def test_kb_question_prefers_the_open_question_of_the_summary(setup):
    client, st = setup
    summ = "Причина: Нет цены.\nОткрытый вопрос клиента: «есть ли российский аналог MDaemon?»."
    did = handoff_dialog(st, ["нужен MDaemon", "есть ли российский аналог MDaemon?", "первый вариант"], summary=summ)
    assert client.get(f"/api/manager/dialogs/{did}", headers=H).json()["kb_question"] == \
        "есть ли российский аналог MDaemon?"


def test_row_question_skips_a_consent_phrase(setup):
    client, st = setup
    did = handoff_dialog(st, ["сколько стоит KL4863RAQFS на 50 узлов?", "да, подготовьте КП"])
    row = [x for x in queue_rows(client) if x["id"] == did][0]
    assert row["question"] == "сколько стоит KL4863RAQFS на 50 узлов?"


def test_summary_points_to_the_open_question_when_it_is_the_same_text(setup):
    client, st = setup
    summ = ("Причина: Тендер.\nКлиенту нужно сейчас: задача не названа, на 50.\n"
            "Открытый вопрос клиента: «Нужен Kaspersky на 50 ПК, закупка по 44-ФЗ».")
    did = handoff_dialog(st, ["Нужен Kaspersky на 50 ПК, закупка по 44-ФЗ"], summary=summ, code="tender")
    s = client.get(f"/api/manager/dialogs/{did}", headers=H).json()["dialog"]["handoff_summary"]
    assert "Клиенту нужно сейчас: см. открытый вопрос клиента, на 50." in s
