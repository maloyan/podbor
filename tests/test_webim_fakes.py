"""Fake agent with canned answers + a wired pair «bot app ↔ Webim emulator» over ASGI (no network)."""
from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
from fastapi import FastAPI

from app.agent.loop import Event
from app.agent.memory import DialogStore
from app.agent.policy import OPERATOR_BUTTON
from app.webim.adapter import WebimBridge, router
from app.webim.client import WebimClient
from app.webim.emulator import Driver, WebimEmulator
from app.webim.state import WebimState

SECRET = "sec-123"
TOKEN = "tok-456"

CARD = {"offer_id": "101", "name": "Kaspersky Endpoint Security для бизнеса Стандартный", "article": "KL4863RAQFS",
        "price": "1 234 ₽", "price_text": "1 234 ₽", "unit": "за единицу", "availability": "в наличии",
        "url": "https://store.softline.ru/kaspersky/kes-std/", "buy_url": "https://store.softline.ru/kaspersky/kes-std/",
        "can_buy": True, "quantity": 50, "total": "61 700 ₽"}

SUMMARY = ("Причина: скидка больше 5 %\nПотребность: защита почты и файлов\nПараметры: quantity=50\n"
           "Предложено: KES Std (id 101): 50 × 1234 = 61700 руб.\n"
           "Рассмотрено (клиенту не показано): Dr.Web (id 202)\nОткрытый вопрос клиента: скидка 15 %?\n"
           "Сводка агента: клиент хочет скидку 15 %")


class FakeAgent:
    """run_turn/call_operator like app.agent.loop.Agent; answers by keywords."""

    def __init__(self, store: DialogStore, delay: float = 0.0):
        self.store = store
        self.delay = delay
        self.turns: list[tuple[str, str, str | None]] = []
        self.fail = False

    async def run_turn(self, dialog_id, message, page_url=None):
        if self.store.get(dialog_id) is None:
            self.store.create(dialog_id, page_url)
        self.turns.append((dialog_id, message, page_url))
        self.store.add_message(dialog_id, "user", message, masked=message)
        yield Event("step", {"n": 0, "tool": "start", "result_summary": "ищу"})
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.fail:
            raise RuntimeError("model down")
        low = message.lower()
        if "скидк" in low:
            self.store.set_status(dialog_id, "handoff", reason="скидка больше 5 %", summary=SUMMARY,
                                  code="client_request")
            out = {"text": "Скидку больше 5 % согласует менеджер. Передаю диалог оператору.", "cards": [],
                   "quick_replies": [OPERATOR_BUTTON], "sources": [], "handoff": True, "kp_url": None}
        elif "длинн" in low:
            out = {"text": ("Абзац про лицензии. " * 60 + "\n\n") * 3, "cards": [], "quick_replies": [],
                   "sources": [], "handoff": False}
        else:
            out = {"text": "Подойдёт Kaspersky Endpoint Security Стандартный.", "cards": [CARD],
                   "quick_replies": ["Оформить КП", "Есть российский аналог?", OPERATOR_BUTTON],
                   "sources": [{"id": "offer:101", "title": "Карточка товара", "url": CARD["url"]}],
                   "handoff": False, "kp_url": "/kp/abc123.pdf", "notice": "Отвечает ИИ-помощник."}
        self.store.add_message(dialog_id, "assistant", out["text"], meta={"rendered": out})
        yield Event("answer", out)
        yield Event("done", {"dialog_id": dialog_id})

    async def call_operator(self, dialog_id, via="button"):
        if self.store.get(dialog_id) is None:
            return None
        self.store.set_status(dialog_id, "handoff", reason="клиент просит оператора", summary=SUMMARY.replace(
            "скидка больше 5 %", "клиент просит оператора"), code="client_request")
        out = {"text": "Передал диалог оператору.", "cards": [], "quick_replies": [], "sources": [],
               "handoff": True, "kp_url": None}
        self.store.add_message(dialog_id, "assistant", out["text"], meta={"rendered": out})
        return out


class Rig:
    def __init__(self, tmp: Path, delay: float = 0.0):
        self.emu = WebimEmulator(token=TOKEN)
        self.agent = FakeAgent(DialogStore(tmp / "dialogs.sqlite"), delay=delay)
        self.app = FastAPI()
        self.app.state.get_agent = lambda: self.agent
        self.app.include_router(router)
        client = WebimClient(base="http://webim.test", token=TOKEN, transport=httpx.ASGITransport(app=self.emu.app))
        self.bridge = WebimBridge(self.app.state.get_agent, WebimState(tmp / "webim.sqlite"), client)
        self.app.state.webim_bridge = self.bridge
        self.drv = Driver(self.emu, f"http://bot.test/webim/webhook/{SECRET}",
                          transport=httpx.ASGITransport(app=self.app),
                          handler_url="http://bot.test/webim/handler/{event}/" + SECRET)

    async def settle(self):
        await self.bridge.drain()


def env(monkeypatch, **extra):
    monkeypatch.setenv("WEBIM_WEBHOOK_SECRET", SECRET)
    monkeypatch.setenv("WEBIM_TYPING_AFTER_S", "0")
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://podbor.example")
    monkeypatch.setenv("MANAGER_TOKEN", "mgr-token")
    for k in ("WEBIM_DEPARTMENT", "WEBIM_OPERATOR_ID", "WEBIM_BUTTONS", "WEBIM_SUMMARY_MODE", "WEBIM_PRIVATE_KEY",
              "WEBIM_BOT_OPERATOR_ID", "WEBIM_GREETING", "WEBIM_BOT_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    for k, v in extra.items():
        monkeypatch.setenv(k, v)
