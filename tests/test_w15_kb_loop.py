"""Wave 15: the learning loop works at once (organizer, 27.11). A manager's answer saved to the knowledge base answers
the next matching question of any client at once, also with a time, a date or a money amount; personal data is
masked in the stored text; the entry is bound to the vendor of its dialog; the manager screen edits and deletes it.
After-purchase problems: the help instruction first, the manager on «не помогло»."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.agent import aftersale
from app.agent.checker import Seen, check_answer
from app.agent.memory import DialogStore
from tests.fakes import FakeCatalog, FakeKB, FakeKP, ScriptedLLM, StreamingScriptedLLM

TOKEN = "t0k-manager"
H = {"X-Manager-Token": TOKEN}
Q1 = "Можно ли перевыставить счёт на другое юрлицо нашей группы компаний?"
A1 = "Да, можно: пришлите новые реквизиты в этот чат, перевыставим в течение одного рабочего дня."


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.delenv("KB_MANAGER_REVIEW", raising=False)
    return DialogStore(tmp_path / "d.sqlite")


# ---------------------------------------------------------------- item 1: no draft by default, PII masked
@pytest.mark.parametrize("answer", [
    "Ключ придёт в течение 30 минут после оплаты.",
    "Курьерская доставка документов по Москве стоит 500 ₽.",
    "Перевыставим счёт до 25.12.2026.",
])
def test_answer_with_time_date_money_is_used_at_once(store, answer):
    eid = store.kb_add("вопрос клиента про счёт и доставку ключа", answer, "Анна")
    row = store.kb_added()[0]
    assert row["id"] == eid and row["draft"] is False
    assert store.kb_added_search("вопрос клиента про счёт и доставку ключа")[0]["id"] == eid


def test_review_switch_keeps_the_draft_path(store, monkeypatch):
    monkeypatch.setenv("KB_MANAGER_REVIEW", "1")
    eid = store.kb_add("как быстро пришлёте счёт на оплату", "Пришлём счёт сегодня до 18:00.", "Анна")
    assert store.kb_added()[0]["draft"] is True
    assert store.kb_added_search("как быстро пришлёте счёт на оплату") == []
    assert store.kb_approve(eid)
    assert store.kb_added_search("как быстро пришлёте счёт на оплату")[0]["id"] == eid


def test_personal_data_is_masked_and_the_entry_is_still_used(store):
    eid = store.kb_add("Куда писать по вопросу закрывающих документов, ИНН 7707083893?",
                       "Пишите менеджеру Иван Петрович Сидоров на ivan.sidorov@example.com или звоните "
                       "+7 495 123-45-67.",
                       "Анна")
    row = store.kb_added()[0]
    for raw in ("ivan.sidorov@example.com", "123-45-67", "7707083893", "Сидоров"):
        assert raw not in row["answer"] and raw not in row["question"]
    assert store.kb_added_search("куда писать по закрывающим документам?")[0]["id"] == eid


# ---------------------------------------------------------------- item 2: paraphrases, product scope, source title
@pytest.mark.parametrize("q", [
    "Нам нужно перевыставить счет на другое юридическое лицо из нашей группы, это возможно?",
    "Подскажите, можно перевыставить счёт на другую компанию нашей группы?",
])
def test_paraphrase_finds_the_entry(store, q):
    eid = store.kb_add(Q1, A1, "Анна")
    hits = store.kb_added_search(q)
    assert hits and hits[0]["id"] == eid


@pytest.mark.parametrize("q", [
    "не знаю, что нужно, но хотим защитить почту и файлы на 50 сотрудников",
    "нужен MDaemon Standard",
    "дайте скидку 15 %",
    "Сколько стоит Kaspersky на 50 ПК?",
    "Как получить счёт на оплату?",
])
def test_other_questions_do_not_get_the_entry(store, q):
    store.kb_add(Q1, A1, "Анна")
    assert store.kb_added_search(q) == []


def test_entry_with_a_vendor_answers_only_that_vendor(store):
    eid = store.kb_add("Как ввести лицензионный ключ после покупки?", "Вкладка «Общие» → «Ввод лицензии».", "Анна",
                       scope=["КриптоПро"])
    q = "Как ввести лицензионный ключ после покупки?"
    assert store.kb_added_search(q, vendor="КриптоПро")[0]["id"] == eid
    assert store.kb_added_search(q, vendor="Kaspersky") == []
    assert store.kb_added_search(q, vendor=None) == []
    general = store.kb_add(Q1, A1, "Анна")
    assert store.kb_added_search(Q1, vendor="Kaspersky")[0]["id"] == general


def test_source_title_and_use_count(store):
    eid = store.kb_add(Q1, A1, "Анна")
    e = store.kb_added_search(Q1)[0]
    assert aftersale.kbm_title(e).startswith("ответ менеджера магазина от ")
    assert len(aftersale.kbm_title(e).split(" от ")[1]) == 10 and "." in aftersale.kbm_title(e)
    store.kb_used(eid)
    store.kb_used(eid)
    assert store.kb_added()[0]["uses"] == 2


def test_checker_takes_money_and_time_of_a_manager_entry():
    seen = Seen()
    text = "Курьерская доставка документов по Москве стоит 1 500 ₽, привезём в течение 2 дней."
    seen.add_source("kbm:1", "ответ менеджера магазина от 27.11.2026", None)
    seen.add_words(text)
    ans = {"text": text, "cards": [], "quick_replies": [], "sources": ["kbm:1"], "handoff": False}
    assert not check_answer(dict(ans), Seen()).ok
    seen.add_known_money(text)
    assert check_answer(dict(ans), seen).ok
    assert Seen.from_json(seen.to_json()).known_money == seen.known_money


async def test_next_client_gets_the_manager_answer_with_a_price(tmp_path, monkeypatch):
    from app.agent.loop import Agent
    from app.agent.notify import TelegramNotifier
    from app.kb.kb import KnowledgeBase

    monkeypatch.setenv("PREFETCH", "1")
    monkeypatch.setenv("FAST_PATHS", "1")
    monkeypatch.delenv("KB_MANAGER_REVIEW", raising=False)
    store = DialogStore(tmp_path / "d.sqlite")
    store.kb_add("Сколько стоит курьерская доставка оригиналов документов?",
                 "Курьерская доставка оригиналов документов по Москве стоит 500 ₽, привезём за 2 рабочих дня.", "Анна")
    agent = Agent(llm=StreamingScriptedLLM([]), catalog=FakeCatalog(),
                  kb=KnowledgeBase(db_path=tmp_path / "d.sqlite"), kp_builder=FakeKP(tmp_path / "kp"),
                  store=store, log_dir=tmp_path / "logs", notifier=TelegramNotifier(None, None))
    ev = [e async for e in agent.run_turn(None, "Сколько будет стоить курьерская доставка оригиналов документов?",
                                          None)]
    a = [e.data for e in ev if e.type == "answer"][0]
    assert "500 ₽" in a["text"] and not a["handoff"]
    assert a["sources"][0]["id"] == "kbm:1"
    assert a["sources"][0]["title"].startswith("ответ менеджера магазина от ")
    assert store.kb_added()[0]["uses"] == 1


# ---------------------------------------------------------------- item 3: manager screen edit / delete
@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("MANAGER_TOKEN", TOKEN)
    monkeypatch.delenv("KB_MANAGER_REVIEW", raising=False)
    from app.agent.loop import Agent
    from app.api.main import create_app
    agent = Agent(llm=ScriptedLLM([]), catalog=FakeCatalog(), kb=FakeKB(), kp_builder=FakeKP(tmp_path / "kp"),
                  store=DialogStore(tmp_path / "d.sqlite"), log_dir=tmp_path / "logs")
    web = tmp_path / "web"
    web.mkdir()
    (web / "index.html").write_text("<html>shop</html>")
    return TestClient(create_app(agent=agent, web_dir=web)), agent.store


def test_api_lists_edits_and_deletes_an_entry(client):
    c, st = client
    eid = st.kb_add(Q1, A1, "Анна")
    items = c.get("/api/manager/kb", headers=H).json()["items"]
    assert items[0]["id"] == eid and items[0]["author"] == "Анна" and items[0]["uses"] == 0 and items[0]["date_ru"]
    r = c.put(f"/api/manager/kb/{eid}", headers=H,
              json={"question": "Можно ли перевыставить счёт на другую компанию группы?",
                    "answer": "Да, пришлите реквизиты, звоните +7 495 123-45-67."})
    assert r.status_code == 200
    e = c.get("/api/manager/kb", headers=H).json()["items"][0]
    assert e["question"].startswith("Можно ли перевыставить счёт на другую компанию") and "123-45-67" not in e["answer"]
    assert c.put(f"/api/manager/kb/{eid}", headers=H, json={"question": "да", "answer": "ок"}).status_code == 422
    assert c.put("/api/manager/kb/999", headers=H, json={"question": Q1, "answer": A1}).status_code == 404
    assert c.put(f"/api/manager/kb/{eid}", json={"question": Q1, "answer": A1}).status_code in (401, 403)
    assert c.delete(f"/api/manager/kb/{eid}").status_code in (401, 403)
    assert c.delete(f"/api/manager/kb/{eid}", headers=H).status_code == 200
    assert c.get("/api/manager/kb", headers=H).json()["items"] == []
    assert c.delete(f"/api/manager/kb/{eid}", headers=H).status_code == 404


def test_reply_saves_the_entry_with_the_vendor_of_the_dialog(client):
    c, st = client
    did = st.create()
    st.add_message(did, "user", "Купили Kaspersky, как перенести лицензию на другой ПК?",
                   masked="Купили Kaspersky, как перенести лицензию на другой ПК?")
    st.set_status(did, "handoff", reason="нет ответа", summary=None, code="no_answer")
    r = c.post(f"/api/manager/dialogs/{did}/reply", headers=H,
               json={"text": "Удалите ключ на старом ПК и введите его на новом, это займёт 5 минут.",
                     "save_to_kb": True, "question": "Как перенести лицензию на другой ПК?", "author": "Анна"})
    assert r.status_code == 200
    e = st.kb_added()[0]
    assert e["draft"] is False and e["dialog_id"] == did


# ---------------------------------------------------------------- item 4: after-purchase problems
@pytest.mark.parametrize("text,topic", [
    ("Оплатили счёт вчера, а ключ так и не пришёл", "key"),
    ("Купили лицензию Kaspersky, ключ не активируется, пишет ошибку", "activation"),
    ("Хочу оформить возврат лицензии, как это сделать?", "refund"),
    ("нужен MDaemon Standard", None),
    ("Оплатил, как долго ждать ключ?", None),
])
def test_after_purchase_topic(text, topic):
    assert aftersale.topic(text) == topic


@pytest.mark.parametrize("text,ok", [
    ("не помогло", True), ("Не помогло, ключа всё равно нет", True), ("так и не нашёл ключ", True),
    ("спасибо, нашёл", False), ("ок", False),
])
def test_not_helped(text, ok):
    assert aftersale.not_helped(text) is ok


@pytest.mark.parametrize("first", [
    "Оплатили счёт вчера, а ключ так и не пришёл",
    "Купили лицензию Kaspersky, ключ не активируется, пишет ошибку",
    "Хочу оформить возврат лицензии, как это сделать?",
])
async def test_after_purchase_instruction_first_then_manager(tmp_path, monkeypatch, first):
    from app.agent.loop import Agent
    from app.agent.notify import TelegramNotifier
    from app.kb.kb import KnowledgeBase

    monkeypatch.setenv("FAST_PATHS", "1")
    store = DialogStore(tmp_path / "d.sqlite")
    agent = Agent(llm=StreamingScriptedLLM([]), catalog=FakeCatalog(),
                  kb=KnowledgeBase(db_path=tmp_path / "d.sqlite"), kp_builder=FakeKP(tmp_path / "kp"),
                  store=store, log_dir=tmp_path / "logs", notifier=TelegramNotifier(None, None))
    ev = [e async for e in agent.run_turn(None, first, None)]
    a = [e.data for e in ev if e.type == "answer"][0]
    did = [e.data for e in ev if e.type == "done"][0]["dialog_id"]
    assert not a["handoff"]
    assert "Если не помогло, напишите — передам менеджеру" in a["text"]
    assert "Позвать оператора" in a["quick_replies"]
    assert any(str(s["id"]).startswith("kb:") for s in a["sources"])
    ev = [e async for e in agent.run_turn(did, "не помогло, ключа нет", None)]
    b = [e.data for e in ev if e.type == "answer"][0]
    assert b["handoff"] is True
    assert store.get(did)["status"] == "handoff"
