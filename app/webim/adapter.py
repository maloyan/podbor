"""Webim adapter: our agent works as an external bot «Умный Бот 2.0» in the Webim chat.

Documentation (read 2026-11-26, notes and quotes in docs/WEBIM.md):
- https://webim.ru/kb/bots/smart-bot/v-2-0.html : the bot API. Asynchronous: the bot answers the webhook with
  HTTP 200 {"result": "ok"} at once and sends its messages later through POST /api/bot/v2/send_message.
  Any other answer moves the chat to the general queue. Events: new_chat, new_message, message_updated.
- https://webim.ru/kb/dev/chat-handlers/overview.html : chat event handlers (chat_started, chat_assigned,
  chat_closed). They carry the start page URL and the full transcript with the operator's answers.

Routes:
- POST /webim/webhook/{secret} (or /webim/webhook?token=...): the bot URL for the Webim admin panel.
- POST /webim/handler/{event}/{secret}: chat event handlers (event = chat_started | chat_assigned | chat_closed).
- GET  /webim/kb-drafts, POST /webim/kb-drafts/{id}/approve | /reject (X-Manager-Token): operator answers from
  closed chats wait here as drafts; only an approved draft goes into the knowledge base of the agent.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import time
from typing import Any, Callable
from urllib.parse import parse_qs

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse

from app.agent.pii import mask_pii
from app.agent.policy import OPERATOR_BUTTON, OPERATOR_BUTTON_EN
from app.api.manager import require_token
from app.webim.client import WebimClient, WebimError
from app.webim.render import buttons_mode, number_choice, render_answer
from app.webim.state import BOT, CLOSED, OPERATOR, WebimState

log = logging.getLogger("podbor.webim")

OK = {"result": "ok"}
TYPING_TEXT = "Ищу в каталоге…"
ERROR_TEXT = "Не получилось ответить сразу. Передаю ваш вопрос оператору, он ответит здесь."
FILE_TEXT = ("Файлы я пока не читаю. Напишите вопрос текстом или нажмите «Позвать оператора».")
NO_OPERATOR_TEXT = ("Операторы сейчас не в сети. Ваш вопрос сохранён, менеджер ответит в рабочее время. "
                    "Пока могу продолжить подбор здесь.")
SUMMARY_HEAD = "Кратко для оператора:"
# lines of the handoff summary that the client may see (no «Рассмотрено (клиенту не показано)», no model text)
SHORT_SUMMARY_KEYS = ("Причина:", "Потребность:", "Параметры:", "Предложено:", "Открытый вопрос клиента:")


def _secret() -> str:
    return os.getenv("WEBIM_WEBHOOK_SECRET") or os.getenv("WEBIM_BOT_TOKEN") or ""


def check_secret(got: str | None) -> None:
    expected = _secret()
    if not expected or not got or not hmac.compare_digest(got, expected):
        raise HTTPException(403, "forbidden")


class WebimBridge:
    """Maps Webim chats to our dialogs, runs the agent in the background, renders and sends the answers."""

    def __init__(self, get_agent: Callable[[], Any], state: WebimState | None = None,
                 client: WebimClient | None = None):
        self.get_agent = get_agent
        self.state = state or WebimState()
        self.client = client or WebimClient()
        self._tasks: set[asyncio.Task] = set()
        self._locks: dict[str, asyncio.Lock] = {}

    # ------------------------------------------------------------------ settings
    @staticmethod
    def typing_after() -> float:
        return float(os.getenv("WEBIM_TYPING_AFTER_S", "4"))

    @staticmethod
    def turn_timeout() -> float:
        return float(os.getenv("WEBIM_TURN_TIMEOUT_S", "45"))

    # ------------------------------------------------------------------ background work
    def spawn(self, coro) -> None:
        t = asyncio.create_task(coro)
        self._tasks.add(t)
        t.add_done_callback(self._done)

    def _done(self, t: asyncio.Task) -> None:
        self._tasks.discard(t)
        if not t.cancelled() and t.exception():
            log.error("webim task failed: %r", t.exception())

    async def drain(self) -> None:
        """Wait for all background turns (tests, shutdown)."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    def _lock(self, chat_id: str) -> asyncio.Lock:
        return self._locks.setdefault(str(chat_id), asyncio.Lock())

    # ------------------------------------------------------------------ bot events
    def accept(self, update: dict) -> str:
        """Check the event, dedupe it and schedule the work. Returns what was done (for logs and tests)."""
        event = update.get("event")
        if event == "new_chat":
            chat_id = str((update.get("chat") or {}).get("id") or "")
            if not chat_id:
                return "ignored:no-chat-id"
            visitor = update.get("visitor") or {}
            row, created = self.state.ensure_chat(chat_id, visitor.get("id"))
            if row["state"] != BOT:
                self.state.set_state(chat_id, BOT)  # «при переводе чата на робота»: the chat came back to the bot
            field = os.getenv("WEBIM_PAGE_URL_FIELD", "page_url")
            self.state.set_page_url(chat_id, (visitor.get("fields") or {}).get(field))
            texts = []
            for m in update.get("messages") or []:
                if isinstance(m, dict) and m.get("kind") == "visitor" and m.get("text"):
                    if not m.get("id") or self.state.first_time(str(m["id"]), chat_id):
                        texts.append(str(m["text"]))
            if texts:
                self.spawn(self.turn(chat_id, "\n".join(texts)))
                return "turn"
            if created and os.getenv("WEBIM_GREETING", "1") != "0":
                self.spawn(self.greet(chat_id))
                return "greet"
            return "new_chat"
        if event == "new_message":
            chat_id = str(update.get("chat_id") or "")
            msg = update.get("message") or {}
            if not chat_id or not isinstance(msg, dict):
                return "ignored:bad"
            mid = str(msg.get("id") or "")
            kind = msg.get("kind")
            if kind == "file_visitor" and (msg.get("data") or {}).get("state") != "ready":
                return "ignored:upload"  # progress events of one file share the message id: answer only «ready»
            if mid and not self.state.first_time(mid, chat_id):
                return "duplicate"
            row, _ = self.state.ensure_chat(chat_id)
            if row["state"] != BOT:
                return f"ignored:{row['state']}"
            if kind == "visitor":
                text = str(msg.get("text") or "").strip()
                if not text:
                    return "ignored:empty"
                if buttons_mode() == "numbers":
                    picked = number_choice(text, row["quick"])
                    if picked:
                        text = picked
                self.spawn(self.turn(chat_id, text))
                return "turn"
            if kind == "keyboard_response":
                button = ((msg.get("data") or {}).get("button") or {})
                text = self.state.button_text(chat_id, str(button.get("id") or "")) or str(button.get("text") or "")
                if not text:
                    return "ignored:button"
                self.spawn(self.turn(chat_id, text))
                return "turn"
            if kind == "file_visitor":
                self.spawn(self.say(chat_id, FILE_TEXT, quick=[OPERATOR_BUTTON]))
                return "file"
            return f"ignored:kind:{kind}"
        return f"ignored:event:{event}"

    # ------------------------------------------------------------------ a turn
    async def greet(self, chat_id: str) -> None:
        text = os.getenv("WEBIM_GREETING_TEXT") or (
            "Здравствуйте! Я ИИ-помощник магазина: подберу лицензию, проверю цену и наличие. "
            "Что нужно? Оператор всегда рядом: кнопка «Позвать оператора».")
        await self.say(chat_id, text)

    async def say(self, chat_id: str, text: str, quick: list[str] | None = None) -> None:
        await self.deliver(chat_id, {"text": text, "quick_replies": quick or []})

    async def turn(self, chat_id: str, text: str) -> None:
        async with self._lock(chat_id):
            row = self.state.chat(chat_id)
            if not row or row["state"] != BOT:
                return
            agent = self.get_agent()
            dialog_id = row["dialog_id"]
            if text.strip() in (OPERATOR_BUTTON, OPERATOR_BUTTON_EN):
                out = await self._operator(agent, dialog_id, row.get("page_url"), via="button")
            else:
                out = await self._run_agent(agent, chat_id, dialog_id, text, row.get("page_url"))
            await self.deliver(chat_id, out)
            if out.get("handoff"):
                await self.handoff(chat_id, dialog_id)

    async def _operator(self, agent: Any, dialog_id: str, page_url: str | None, via: str) -> dict:
        if agent.store.get(dialog_id) is None:
            agent.store.create(dialog_id, page_url)
        out = await agent.call_operator(dialog_id, via=via)
        return out or {"text": ERROR_TEXT, "handoff": True}

    async def _run_agent(self, agent: Any, chat_id: str, dialog_id: str, text: str, page_url: str | None) -> dict:
        """Consume the event stream to the final answer. A slow turn first sends one short «Ищу в каталоге…»."""
        answer: dict | None = None

        async def consume():
            nonlocal answer
            async for ev in agent.run_turn(dialog_id, text, page_url):
                if getattr(ev, "type", None) == "answer":
                    answer = ev.data

        async def typing():
            await asyncio.sleep(self.typing_after())
            await self._send_texts(chat_id, [os.getenv("WEBIM_TYPING_TEXT", TYPING_TEXT)])

        typer = asyncio.create_task(typing()) if self.typing_after() > 0 else None
        try:
            await asyncio.wait_for(consume(), timeout=self.turn_timeout())
        except Exception as e:  # timeout or an agent failure: the client must not wait in silence
            log.error("webim turn failed chat=%s dialog=%s: %r", chat_id, dialog_id, e)
            answer = None
        finally:
            if typer:
                typer.cancel()
        if answer is None:
            try:
                await self._operator(agent, dialog_id, page_url, via="webim_error")
            except Exception as e:  # the hand-off below still runs
                log.error("webim operator fallback failed: %r", e)
            return {"text": ERROR_TEXT, "handoff": True}
        return answer

    # ------------------------------------------------------------------ send
    async def _send_texts(self, chat_id: str, texts: list[str]) -> bool:
        for t in texts:
            try:
                await self.client.send_text(chat_id, t)
                self.state.remember_sent(chat_id, t)
            except WebimError as e:
                log.error("webim send failed chat=%s: %s", chat_id, e)
                if e.code == "chat-not-found":  # closed, in the queue or not on the bot any more
                    self.state.set_state(chat_id, CLOSED)
                return False
        return True

    async def deliver(self, chat_id: str, out: dict) -> None:
        r = render_answer(out)
        if not await self._send_texts(chat_id, r.texts):
            return
        self.state.set_quick(chat_id, r.quick)
        if r.keyboard and not out.get("handoff"):
            try:
                await self.client.send_keyboard(chat_id, r.keyboard)
                self.state.save_buttons(chat_id, r.buttons)
            except WebimError as e:  # buttons are a convenience: the text already went out
                log.error("webim keyboard failed chat=%s: %s", chat_id, e)

    # ------------------------------------------------------------------ hand-off
    def _summary(self, dialog_id: str) -> str:
        try:
            d = self.get_agent().store.get(dialog_id) or {}
        except Exception:
            d = {}
        return str(d.get("handoff_summary") or "")

    async def handoff(self, chat_id: str, dialog_id: str) -> None:
        """Summary for the operator, then redirect_chat; after it the bot is silent in this chat."""
        summary = self._summary(dialog_id)
        mode = os.getenv("WEBIM_SUMMARY_MODE", "short")
        if summary and mode != "none":
            short = "\n".join(line for line in summary.splitlines() if line.startswith(SHORT_SUMMARY_KEYS))
            sent = False
            if mode == "for_operator":  # NOT documented for bots: try it, fall back to the short visible note
                try:
                    await self.client.send_text(chat_id, f"{SUMMARY_HEAD}\n{summary}", kind="for_operator")
                    self.state.remember_sent(chat_id, f"{SUMMARY_HEAD}\n{summary}")
                    sent = True
                except WebimError as e:
                    log.warning("webim for_operator note refused: %s", e)
            if not sent and short:
                await self._send_texts(chat_id, [f"{SUMMARY_HEAD}\n{short}"])
        dep = os.getenv("WEBIM_DEPARTMENT") or None
        op = int(os.getenv("WEBIM_OPERATOR_ID")) if os.getenv("WEBIM_OPERATOR_ID", "").isdigit() else None
        question = self._last_question(dialog_id)
        try:
            await self.client.redirect(chat_id, dep_key=None if op else dep, operator_id=op)
        except WebimError as e:
            log.error("webim redirect failed chat=%s: %s", chat_id, e)
            if e.code in ("chat-not-found",):
                self.state.set_state(chat_id, CLOSED)
                return
            try:  # the department or the operator is offline or unknown: the general queue
                await self.client.redirect(chat_id)
            except WebimError as e2:
                log.error("webim redirect to the queue failed chat=%s: %s", chat_id, e2)
                await self._send_texts(chat_id, [NO_OPERATOR_TEXT])
                return  # the bot keeps the chat; our manager screen still shows the dialog in the queue
        self.state.mark_handoff(chat_id, question)

    def _last_question(self, dialog_id: str) -> str | None:
        try:
            msgs = self.get_agent().store.messages(dialog_id)
        except Exception:
            return None
        for m in reversed(msgs):
            if m.get("role") == "user":
                return m.get("masked") or mask_pii(m.get("content") or "")
        return None

    # ------------------------------------------------------------------ chat event handlers
    def on_chat_event(self, event: str, chat: dict) -> str:
        chat_id = str(chat.get("id") or "")
        if not chat_id:
            return "ignored:no-chat-id"
        if event == "chat_started":
            url = (chat.get("start_page") or {}).get("url") or ((chat.get("visit_session") or {}).get(
                "landing_page") or {}).get("url")
            self.state.set_page_url(chat_id, url)
            return "page_url" if url else "chat_started"
        row = self.state.chat(chat_id)
        if not row:
            return "ignored:unknown-chat"
        if event == "chat_assigned":
            bot_id = os.getenv("WEBIM_BOT_OPERATOR_ID", "")
            op = str((chat.get("operator") or {}).get("id") or "")
            if bot_id and op and op != bot_id and row["state"] == BOT:
                self.state.set_state(chat_id, OPERATOR)  # a person took the chat: the bot is silent
                return "operator"
            return "chat_assigned"
        if event == "chat_closed":
            n = self._learn(row, chat)
            self.state.set_state(chat_id, CLOSED)
            try:
                st = self.get_agent().store
                if st.get(row["dialog_id"]) is not None:
                    st.set_status(row["dialog_id"], "closed")
            except Exception as e:
                log.warning("webim: cannot close dialog %s: %r", row["dialog_id"], e)
            return f"closed:{n}"
        return f"ignored:event:{event}"

    def _learn(self, row: dict, chat: dict) -> int:
        """The operator's answer to a handed-off question → a DRAFT knowledge base entry (approval needed).
        Also copies the operator's messages into our dialog history (role manager)."""
        if not row.get("handoff_at"):
            return 0
        bot_id = os.getenv("WEBIM_BOT_OPERATOR_ID", "")
        sent = {s.strip() for s in row.get("sent") or []}
        msgs = [m for m in chat.get("messages") or [] if isinstance(m, dict)]
        human: list[str] = []
        first_human = None
        for i, m in enumerate(msgs):
            text = str(m.get("message") or m.get("text") or "").strip()
            if m.get("kind") != "operator" or len(text) < 3:
                continue
            if bot_id and str(m.get("operator_id") or "") == bot_id:
                continue
            if text in sent or any(text in s or s in text for s in sent if len(s) > 20):
                continue
            first_human = i if first_human is None else first_human
            human.append(text)
        if not human:
            return 0
        question = row.get("handoff_question") or next(
            (str(m.get("message") or "") for m in reversed(msgs[:first_human]) if m.get("kind") == "visitor"), "")
        author = (chat.get("operator") or {}).get("name") or "оператор Webim"
        try:
            st = self.get_agent().store
            if st.get(row["dialog_id"]) is not None:
                for t in human:
                    st.add_message(row["dialog_id"], "manager", t, meta={"source": "webim", "operator": author})
        except Exception as e:
            log.warning("webim: cannot copy operator messages: %r", e)
        question = mask_pii(question).strip()
        answer = mask_pii("\n".join(human))[:2000].strip()
        if not question:
            return 0
        return 1 if self.state.add_kb_draft(row["chat_id"], row["dialog_id"], question, answer, author) else 0

    def approve(self, draft_id: int, author: str | None = None) -> int:
        d = self.state.kb_draft(draft_id)
        if not d:
            raise HTTPException(404, "нет черновика")
        if d["status"] == "approved":
            return int(d["kb_id"])
        if d["status"] != "draft":
            raise HTTPException(409, f"черновик в статусе {d['status']}")
        kb_id = self.get_agent().store.kb_add(d["question"], d["answer"], (author or d["author"] or "")[:80],
                                              d["dialog_id"])
        self.state.set_kb_draft(draft_id, "approved", kb_id)
        return int(kb_id)


# ---------------------------------------------------------------------- HTTP
router = APIRouter(prefix="/webim", tags=["webim"])


def get_bridge(request: Request) -> WebimBridge:
    app = request.app
    bridge = getattr(app.state, "webim_bridge", None)
    if bridge is None:
        bridge = WebimBridge(app.state.get_agent)
        app.state.webim_bridge = bridge
    return bridge


async def _json(request: Request) -> dict:
    try:
        data = json.loads(await request.body() or b"{}")
    except ValueError:
        raise HTTPException(400, "bad json")
    if not isinstance(data, dict):
        raise HTTPException(400, "bad json")
    return data


@router.post("/webhook/{secret}")
async def webhook_path(secret: str, request: Request):
    check_secret(secret)
    return await _webhook(request)


@router.post("/webhook")
async def webhook_query(request: Request):
    check_secret(request.query_params.get("token"))
    return await _webhook(request)


async def _webhook(request: Request):
    update = await _json(request)
    t0 = time.monotonic()
    what = get_bridge(request).accept(update)
    log.info("webim event=%s → %s (%d ms)", update.get("event"), what, int((time.monotonic() - t0) * 1000))
    return JSONResponse(OK)


def verify_handler_signature(chat_raw: str, form: dict) -> bool:
    """crc = md5(chat + private key) (handlers v1-3); signature = HMAC-SHA256(key, chat) (v4).
    Hex digest is an assumption: the documentation does not name the encoding. No key set = no check."""
    key = os.getenv("WEBIM_PRIVATE_KEY", "")
    if not key:
        return True
    if form.get("signature"):
        mac = hmac.new(key.encode(), chat_raw.encode(), hashlib.sha256).hexdigest()
        return hmac.compare_digest(mac, form["signature"].lower())
    if form.get("crc"):
        return hmac.compare_digest(hashlib.md5((chat_raw + key).encode()).hexdigest(), form["crc"].lower())
    return False


@router.post("/handler/{event}/{secret}")
async def chat_handler(event: str, secret: str, request: Request):
    check_secret(secret)
    body = (await request.body()).decode("utf-8", "replace")
    if request.headers.get("content-type", "").startswith("application/json"):
        data = json.loads(body or "{}")
        chat_raw = json.dumps(data.get("chat", data), ensure_ascii=False)
        form = {k: v for k, v in data.items() if k in ("crc", "signature")}
    else:
        form = {k: v[0] for k, v in parse_qs(body, keep_blank_values=True).items()}
        chat_raw = form.get("chat", "")
    if not verify_handler_signature(chat_raw, form):
        raise HTTPException(403, "bad signature")
    try:
        chat = json.loads(chat_raw or "{}")
    except ValueError:
        raise HTTPException(400, "bad chat json")
    what = get_bridge(request).on_chat_event(event, chat if isinstance(chat, dict) else {})
    log.info("webim handler=%s chat=%s → %s", event, (chat or {}).get("id"), what)
    return {"ok": True, "result": what}


@router.get("/kb-drafts", dependencies=[Depends(require_token)])
def kb_drafts(request: Request, status: str | None = "draft"):
    return {"items": get_bridge(request).state.kb_drafts(status or None)}


@router.post("/kb-drafts/{draft_id}/approve", dependencies=[Depends(require_token)])
def kb_approve(draft_id: int, request: Request):
    author = request.headers.get("x-manager-name")
    return {"ok": True, "kb_id": get_bridge(request).approve(draft_id, author)}


@router.post("/kb-drafts/{draft_id}/reject", dependencies=[Depends(require_token)])
def kb_reject(draft_id: int, request: Request):
    b = get_bridge(request)
    if not b.state.kb_draft(draft_id):
        raise HTTPException(404, "нет черновика")
    b.state.set_kb_draft(draft_id, "rejected")
    return {"ok": True}
