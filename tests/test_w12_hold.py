"""Wave 12, batch 3 item K: the agent never speaks over a manager.

Sequence of the task owner's probe UI-2 (paraphrased): a hand-off, a manager claims and replies, the client thanks
and waits → no model call, no text about a mistake, the manager sees «клиент ответил». After close (or «вернуть
агенту») the agent answers again."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.agent.loop import Agent
from app.agent.memory import DialogStore
from app.api.main import create_app
from tests.fakes import FakeCatalog, FakeKB, FakeKP, ScriptedLLM
from tests.test_api_main import chat
from tests.test_api_manager_w8 import H, TOKEN, handoff_dialog


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("MANAGER_TOKEN", TOKEN)
    monkeypatch.setenv("DEMO_AUTOSEED", "0")
    monkeypatch.setenv("DEMO_DIALOGS_PATH", str(tmp_path / "demo.sqlite"))
    llm = ScriptedLLM([])
    agent = Agent(llm=llm, catalog=FakeCatalog(), kb=FakeKB(), kp_builder=FakeKP(tmp_path / "kp"),
                  store=DialogStore(tmp_path / "d.sqlite"), log_dir=tmp_path / "logs")
    web = tmp_path / "web"
    web.mkdir()
    (web / "index.html").write_text("<html>shop</html>")
    return TestClient(create_app(agent=agent, web_dir=web)), agent, llm


def _answer(events):
    return next(d for e, d in events if e == "answer")


def _row(client, did):
    return [x for x in client.get("/api/manager/dialogs", headers=H).json()["dialogs"] if x["id"] == did][0]


def test_client_message_after_manager_reply_never_reaches_the_model(setup):
    client, agent, llm = setup
    did = handoff_dialog(agent.store, ["12 лицензий МойОфис для школы, электронный аукцион, КП?"], code="tender")
    assert client.post(f"/api/manager/dialogs/{did}/claim", headers=H, json={"name": "Анна"}).status_code == 200
    assert client.post(f"/api/manager/dialogs/{did}/reply", headers=H,
                       json={"text": "Менеджер на связи, готовлю КП."}).status_code == 200
    ev = chat(client, dialog_id=did, message="спасибо, ждём КП")
    ans = _answer(ev)
    assert llm.seen == []  # no model call
    assert "ошиб" not in ans["text"].lower()
    assert "менеджер" in ans["text"].lower()
    assert _row(client, did)["mgr_state"] == "client_replied"
    ev2 = chat(client, dialog_id=did, message="и счёт тоже, пожалуйста")
    assert llm.seen == []
    assert _answer(ev2)["text"] != ans["text"] or "уже" in _answer(ev2)["text"]


def test_after_close_the_agent_answers_again(setup):
    client, agent, llm = setup
    did = handoff_dialog(agent.store, ["нужна цена"], code="no_price")
    client.post(f"/api/manager/dialogs/{did}/claim", headers=H, json={"name": "Анна"})
    client.post(f"/api/manager/dialogs/{did}/reply", headers=H, json={"text": "Цена 1000 ₽", "close": True})
    llm.script.append({"text": "Слушаю вас, чем помочь?", "cards": [], "quick_replies": [], "sources": [],
                       "handoff": False})
    ans = _answer(chat(client, dialog_id=did, message="а ещё вопрос про ключи"))
    assert llm.seen  # the agent is back


def test_return_to_agent_endpoint(setup):
    client, agent, llm = setup
    did = handoff_dialog(agent.store, ["нужна цена"], code="no_price")
    client.post(f"/api/manager/dialogs/{did}/claim", headers=H, json={"name": "Анна"})
    assert client.post(f"/api/manager/dialogs/{did}/return", headers=H, json={"name": "Анна"}).status_code == 200
    llm.script.append({"text": "Слушаю вас, чем помочь?", "cards": [], "quick_replies": [], "sources": [],
                       "handoff": False})
    chat(client, dialog_id=did, message="ещё вопрос")
    assert llm.seen


def test_operator_button_holds_the_dialog(setup):
    client, agent, llm = setup
    did = agent.store.create()
    agent.store.add_message(did, "user", "KES на 30 ПК", masked="KES на 30 ПК")
    r = client.post(f"/api/dialogs/{did}/operator", headers={"X-Dialog-Key": agent.store.dialog_key(did)})
    assert r.status_code == 200
    chat(client, dialog_id=did, message="а пока скажите цену")
    assert llm.seen == []


def test_manager_message_is_marked_trusted_for_the_model(setup):
    _client, agent, _llm = setup
    did = agent.store.create()
    agent.store.add_message(did, "manager", "Менеджер на связи.")
    _s, msgs = agent.store.history_for_model(did)
    assert "сообщение менеджера магазина (достоверно)" in msgs[-1]["content"]
