"""Webim adapter against the emulator: token check, events, dialog mapping, hand-off, slow agent, dedupe, learning."""
import asyncio
import hashlib
import json
from urllib.parse import urlencode

import httpx

from app.agent.policy import OPERATOR_BUTTON
from app.webim.state import BOT, CLOSED, OPERATOR
from tests.test_webim_fakes import SECRET, TOKEN, Rig, env


async def post(rig, url, body):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=rig.app), base_url="http://bot.test") as c:
        return await c.post(url, json=body)


async def test_token_check(tmp_path, monkeypatch):
    env(monkeypatch)
    rig = Rig(tmp_path)
    ev = {"event": "new_chat", "chat": {"id": 1}, "visitor": {"id": "v"}}
    assert (await post(rig, "/webim/webhook/wrong", ev)).status_code == 403
    assert (await post(rig, "/webim/webhook", ev)).status_code == 403
    assert (await post(rig, "/webim/webhook?token=wrong", ev)).status_code == 403
    r = await post(rig, f"/webim/webhook?token={SECRET}", ev)
    assert r.status_code == 200 and r.json() == {"result": "ok"}
    r = await post(rig, f"/webim/webhook/{SECRET}", ev)
    assert r.status_code == 200 and r.json() == {"result": "ok"}
    await rig.settle()


async def test_no_secret_configured_rejects_all(tmp_path, monkeypatch):
    env(monkeypatch)
    monkeypatch.delenv("WEBIM_WEBHOOK_SECRET")
    rig = Rig(tmp_path)
    assert (await post(rig, "/webim/webhook/anything", {"event": "x"})).status_code == 403
    assert (await post(rig, "/webim/webhook?token=", {"event": "x"})).status_code == 403


async def test_bot_token_is_the_fallback_secret(tmp_path, monkeypatch):
    env(monkeypatch, WEBIM_BOT_TOKEN=TOKEN)
    monkeypatch.delenv("WEBIM_WEBHOOK_SECRET")
    rig = Rig(tmp_path)
    assert (await post(rig, f"/webim/webhook/{TOKEN}", {"event": "unknown"})).status_code == 200


async def test_new_chat_greets_and_message_gets_card_and_buttons(tmp_path, monkeypatch):
    env(monkeypatch)
    rig = Rig(tmp_path)
    cid, r = await rig.drv.new_chat()
    assert r.json() == {"result": "ok"}
    await rig.settle()
    assert "ИИ-помощник" in rig.emu.texts(cid)[0]
    r = await rig.drv.visitor_says(cid, "нужен антивирус на 50 сотрудников")
    assert r.json() == {"result": "ok"}
    await rig.settle()
    texts = rig.emu.texts(cid)
    answer = "\n".join(texts[1:])
    assert "Артикул: KL4863RAQFS" in answer and "Кол-во: 50 · итого: 61 700 ₽" in answer
    assert "https://podbor.example/kp/abc123.pdf" in answer
    boards = [m for m in rig.emu.bot_messages(cid) if m["kind"] == "keyboard"]
    assert [b["text"] for row in boards[-1]["buttons"] for b in row] == [
        "Оформить КП", "Есть российский аналог?", OPERATOR_BUTTON]


async def test_messages_in_new_chat_start_a_turn(tmp_path, monkeypatch):
    env(monkeypatch)
    rig = Rig(tmp_path)
    cid, _ = await rig.drv.new_chat(["Здравствуйте", "нужен антивирус"])
    await rig.settle()
    assert rig.agent.turns[-1][1] == "Здравствуйте\nнужен антивирус"
    assert not any("ИИ-помощник магазина" in t for t in rig.emu.texts(cid))  # no greeting when the client wrote


async def test_dialog_mapping_and_page_url(tmp_path, monkeypatch):
    env(monkeypatch)
    rig = Rig(tmp_path)
    cid, _ = await rig.drv.new_chat()
    r = await rig.drv.chat_started(cid, "https://store.softline.ru/kaspersky/")
    assert r.status_code == 200
    await rig.drv.visitor_says(cid, "привет")
    await rig.drv.visitor_says(cid, "ещё вопрос")
    cid2, _ = await rig.drv.new_chat(["другой клиент"])
    await rig.settle()
    d1 = {t[0] for t in rig.agent.turns if t[1] in ("привет", "ещё вопрос")}
    d2 = {t[0] for t in rig.agent.turns if t[1] == "другой клиент"}
    assert len(d1) == 1 and len(d2) == 1 and d1 != d2
    assert rig.bridge.state.chat(cid)["dialog_id"] in d1
    assert rig.agent.turns[0][2] == "https://store.softline.ru/kaspersky/"


async def test_button_click_maps_to_text(tmp_path, monkeypatch):
    env(monkeypatch)
    rig = Rig(tmp_path)
    cid, _ = await rig.drv.new_chat(["антивирус"])
    await rig.settle()
    await rig.drv.click(cid, 2)
    await rig.settle()
    assert rig.agent.turns[-1][1] == "Есть российский аналог?"


async def test_number_fallback(tmp_path, monkeypatch):
    env(monkeypatch, WEBIM_BUTTONS="numbers")
    rig = Rig(tmp_path)
    cid, _ = await rig.drv.new_chat(["антивирус"])
    await rig.settle()
    assert not [m for m in rig.emu.bot_messages(cid) if m["kind"] == "keyboard"]
    assert "Ответьте цифрой:" in rig.emu.texts(cid)[-1]
    await rig.drv.visitor_says(cid, "1")
    await rig.settle()
    assert rig.agent.turns[-1][1] == "Оформить КП"


async def test_handoff_sequence_and_silence_after_redirect(tmp_path, monkeypatch):
    env(monkeypatch, WEBIM_DEPARTMENT="sales")
    rig = Rig(tmp_path)
    cid, _ = await rig.drv.new_chat(["антивирус на 50"])
    await rig.settle()
    await rig.drv.visitor_says(cid, "дайте скидку 15 %")
    await rig.settle()
    methods = [(c["method"], (c["body"].get("message") or {}).get("text", "")) for c in rig.emu.calls]
    i_answer = next(i for i, (m, t) in enumerate(methods) if "согласует менеджер" in t)
    i_note = next(i for i, (m, t) in enumerate(methods) if t.startswith("Кратко для оператора:"))
    i_redirect = next(i for i, (m, _) in enumerate(methods) if m == "redirect_chat")
    assert i_answer < i_note < i_redirect
    note = methods[i_note][1]
    assert "Потребность: защита почты и файлов" in note and "Открытый вопрос клиента" in note
    assert "Рассмотрено" not in note and "Сводка агента" not in note  # internal lines stay off the client's screen
    assert rig.emu.calls_of("redirect_chat")[0]["body"] == {"chat_id": cid, "dep_key": "sales"}
    assert rig.bridge.state.chat(cid)["state"] == OPERATOR
    n_turns, n_calls = len(rig.agent.turns), len(rig.emu.calls)
    r = await rig.drv.visitor_says(cid, "алло?")
    await rig.settle()
    assert r.json() == {"result": "ok"}
    assert len(rig.agent.turns) == n_turns and len(rig.emu.calls) == n_calls  # the bot is silent
    # Webim gives the chat back to the bot: new_chat with the same id
    await rig.drv.new_chat(chat_id=cid)
    await rig.settle()
    assert rig.bridge.state.chat(cid)["state"] == BOT
    await rig.drv.visitor_says(cid, "ещё антивирус")
    await rig.settle()
    assert rig.agent.turns[-1][1] == "ещё антивирус"


async def test_operator_button_hands_off_without_the_model(tmp_path, monkeypatch):
    env(monkeypatch)
    rig = Rig(tmp_path)
    cid, _ = await rig.drv.new_chat(["антивирус"])
    await rig.settle()
    n = len(rig.agent.turns)
    await rig.drv.click(cid, 3)
    await rig.settle()
    assert len(rig.agent.turns) == n
    assert rig.emu.calls_of("redirect_chat")[0]["body"] == {"chat_id": cid}  # no department: the general queue
    assert "Передал диалог оператору." in rig.emu.texts(cid)


async def test_missing_department_falls_back_to_queue(tmp_path, monkeypatch):
    env(monkeypatch, WEBIM_DEPARTMENT="nope")
    rig = Rig(tmp_path)
    rig.emu.missing_deps.add("nope")
    cid, _ = await rig.drv.new_chat(["скидка 20 %"])
    await rig.settle()
    bodies = [c["body"] for c in rig.emu.calls_of("redirect_chat")]
    assert bodies == [{"chat_id": cid, "dep_key": "nope"}, {"chat_id": cid}]
    assert rig.bridge.state.chat(cid)["state"] == OPERATOR


async def test_for_operator_mode_sends_full_note(tmp_path, monkeypatch):
    env(monkeypatch, WEBIM_SUMMARY_MODE="for_operator")
    rig = Rig(tmp_path)
    cid, _ = await rig.drv.new_chat(["скидка 20 %"])
    await rig.settle()
    notes = [m for m in rig.emu.bot_messages(cid) if m["kind"] == "for_operator"]
    assert notes and "Рассмотрено" in notes[0]["text"]


async def test_slow_agent_sends_typing_first(tmp_path, monkeypatch):
    env(monkeypatch, WEBIM_TYPING_AFTER_S="0.05", WEBIM_GREETING="0")
    rig = Rig(tmp_path, delay=0.3)
    cid, r = await asyncio.wait_for(rig.drv.new_chat(["антивирус"]), timeout=0.2)  # the webhook does not wait
    assert r.json() == {"result": "ok"}
    await rig.settle()
    texts = rig.emu.texts(cid)
    assert texts[0] == "Ищу в каталоге…" and "Kaspersky" in texts[1]


async def test_fast_agent_sends_no_typing(tmp_path, monkeypatch):
    env(monkeypatch, WEBIM_TYPING_AFTER_S="1", WEBIM_GREETING="0")
    rig = Rig(tmp_path)
    cid, _ = await rig.drv.new_chat(["антивирус"])
    await rig.settle()
    assert "Ищу в каталоге…" not in rig.emu.texts(cid)


async def test_agent_timeout_or_error_hands_off(tmp_path, monkeypatch):
    env(monkeypatch, WEBIM_TURN_TIMEOUT_S="0.05", WEBIM_GREETING="0")
    rig = Rig(tmp_path, delay=0.5)
    cid, _ = await rig.drv.new_chat(["антивирус"])
    await rig.settle()
    assert any("Передаю ваш вопрос оператору" in t for t in rig.emu.texts(cid))
    assert rig.emu.calls_of("redirect_chat")
    env(monkeypatch, WEBIM_GREETING="0")
    rig2 = Rig(tmp_path / "b")
    rig2.agent.fail = True
    cid2, _ = await rig2.drv.new_chat(["антивирус"])
    await rig2.settle()
    assert rig2.emu.calls_of("redirect_chat")


async def test_unknown_event_and_kinds_are_ignored_with_200(tmp_path, monkeypatch):
    env(monkeypatch)
    rig = Rig(tmp_path)
    r = await rig.drv.raw({"event": "something_new", "chat_id": 5})
    assert r.status_code == 200 and r.json() == {"result": "ok"}
    cid, _ = await rig.drv.new_chat()
    await rig.settle()
    r = await rig.drv.raw({"event": "message_updated", "chat_id": cid, "message": {"id": "m", "kind": "visitor",
                                                                                    "text": "x"}})
    assert r.json() == {"result": "ok"}
    r = await rig.drv.raw({"event": "new_message", "chat_id": cid, "message": {"id": "m2", "kind": "info"}})
    assert r.json() == {"result": "ok"}
    await rig.settle()
    assert rig.agent.turns == []


async def test_duplicate_delivery_is_idempotent(tmp_path, monkeypatch):
    env(monkeypatch, WEBIM_GREETING="0")
    rig = Rig(tmp_path)
    cid, _ = await rig.drv.new_chat()
    await rig.drv.visitor_says(cid, "антивирус", msg_id="same-id")
    await rig.drv.visitor_says(cid, "антивирус", msg_id="same-id")
    await rig.settle()
    assert len(rig.agent.turns) == 1


async def test_file_is_answered_once_on_ready(tmp_path, monkeypatch):
    env(monkeypatch, WEBIM_GREETING="0")
    rig = Rig(tmp_path)
    cid, _ = await rig.drv.new_chat()
    rs = await rig.drv.send_file(cid)
    await rig.settle()
    assert all(r.json() == {"result": "ok"} for r in rs)
    assert sum("Файлы я пока не читаю" in t for t in rig.emu.texts(cid)) == 1


async def test_send_to_closed_chat_marks_it_closed(tmp_path, monkeypatch):
    env(monkeypatch, WEBIM_GREETING="0")
    rig = Rig(tmp_path)
    cid, _ = await rig.drv.new_chat()
    rig.emu.chats[cid].closed = True  # Webim closed it: send_message → chat-not-found
    await rig.drv.visitor_says(cid, "антивирус")
    await rig.settle()
    assert rig.bridge.state.chat(cid)["state"] == CLOSED


async def test_operator_answer_becomes_kb_draft_only_after_approval(tmp_path, monkeypatch):
    env(monkeypatch, WEBIM_GREETING="0")
    rig = Rig(tmp_path)
    cid, _ = await rig.drv.new_chat(["антивирус на 50"])
    await rig.settle()
    await rig.drv.visitor_says(cid, "дайте скидку 15 %")
    await rig.settle()
    await rig.drv.operator_says(cid, "Скидку 10 % даём от 100 лицензий, на 50 могу дать 7 % по купону.")
    r = await rig.drv.chat_closed(cid)
    assert r.status_code == 200 and r.json()["result"] == "closed:1"
    assert rig.bridge.state.chat(cid)["state"] == CLOSED
    assert rig.agent.store.kb_added() == []  # never auto-published
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=rig.app), base_url="http://bot.test") as c:
        assert (await c.get("/webim/kb-drafts")).status_code == 401
        items = (await c.get("/webim/kb-drafts", headers={"X-Manager-Token": "mgr-token"})).json()["items"]
        assert len(items) == 1
        d = items[0]
        assert d["question"] == "дайте скидку 15 %" and d["answer"].startswith("Скидку 10 %")
        assert d["author"] == "Анна" and d["status"] == "draft"
        assert "Kaspersky" not in d["answer"] and "Кратко для оператора" not in d["answer"]  # bot texts excluded
        r = await c.post(f"/webim/kb-drafts/{d['id']}/approve", headers={"X-Manager-Token": "mgr-token"})
        assert r.status_code == 200
    kb = rig.agent.store.kb_added()
    assert len(kb) == 1 and kb[0]["question"] == "дайте скидку 15 %"
    roles = [m["role"] for m in rig.agent.store.messages(rig.bridge.state.chat(cid)["dialog_id"])]
    assert "manager" in roles
    # the same transcript again (a repeat of the handler) adds no second draft
    await rig.drv.chat_closed(cid)
    assert len(rig.bridge.state.kb_drafts(None)) == 1


async def test_closed_chat_without_handoff_gives_no_draft(tmp_path, monkeypatch):
    env(monkeypatch, WEBIM_GREETING="0")
    rig = Rig(tmp_path)
    cid, _ = await rig.drv.new_chat(["антивирус"])
    await rig.settle()
    r = await rig.drv.chat_closed(cid)
    assert r.json()["result"] == "closed:0"
    assert rig.bridge.state.kb_drafts() == []


async def test_chat_assigned_to_a_person_silences_the_bot(tmp_path, monkeypatch):
    env(monkeypatch, WEBIM_BOT_OPERATOR_ID="1", WEBIM_GREETING="0")
    rig = Rig(tmp_path)
    cid, _ = await rig.drv.new_chat()
    r = await rig.drv.handler("chat_assigned", rig.drv._chat_payload(cid, operator={"id": 240557, "name": "Анна"}))
    assert r.json()["result"] == "operator"
    assert rig.bridge.state.chat(cid)["state"] == OPERATOR


async def test_handler_signature(tmp_path, monkeypatch):
    env(monkeypatch, WEBIM_PRIVATE_KEY="pk")
    rig = Rig(tmp_path)
    cid, _ = await rig.drv.new_chat()
    await rig.settle()
    chat = json.dumps({"id": cid, "start_page": {"url": "https://s/p"}})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=rig.app), base_url="http://bot.test") as c:
        url = f"/webim/handler/chat_started/{SECRET}"
        hdr = {"Content-Type": "application/x-www-form-urlencoded"}
        bad = await c.post(url, content=urlencode({"chat": chat, "crc": "0" * 32}), headers=hdr)
        assert bad.status_code == 403
        crc = hashlib.md5((chat + "pk").encode()).hexdigest()
        ok = await c.post(url, content=urlencode({"chat": chat, "crc": crc}), headers=hdr)
        assert ok.status_code == 200 and ok.json()["result"] == "page_url"
        assert (await c.post(f"/webim/handler/chat_started/wrong", content=urlencode({"chat": chat, "crc": crc}),
                             headers=hdr)).status_code == 403
    assert rig.bridge.state.chat(cid)["page_url"] == "https://s/p"


async def test_bot_calls_carry_the_webim_token(tmp_path, monkeypatch):
    env(monkeypatch)
    rig = Rig(tmp_path)
    rig.bridge.client.token = "wrong"
    cid, _ = await rig.drv.new_chat(["антивирус"])
    await rig.settle()
    assert rig.emu.calls and all(c["status"] == 403 for c in rig.emu.calls)
