"""A small Webim emulator for tests and demos. It plays the Webim side of «Умный Бот 2.0»:

- sends bot events (new_chat, new_message with text, button clicks and files) to the bot URL,
- sends chat event handlers (chat_started, chat_closed with a transcript) like Webim does (form, crc),
- serves the Webim API that the bot calls: POST /api/bot/v2/send_message | redirect_chat | close_chat, with the
  «Authorization: Token» check, and records every call.
After redirect_chat or close_chat the chat is no longer on the bot: send_message then returns chat-not-found,
as the documentation says.

It is built from the documentation of 2026-11-26 (docs/WEBIM.md), not from a live Webim account.

CLI (a person types as the visitor and sees what Webim receives):
    python -m app.webim.emulator --bot-url http://127.0.0.1:8080/webim/webhook/<secret> --port 8799
The bot server must run with WEBIM_API_BASE=http://127.0.0.1:8799 and the same WEBIM_BOT_TOKEN (--token).
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

BUTTON_ID_CHARS = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_")


@dataclass
class EmuChat:
    id: int
    visitor_id: str
    on_bot: bool = True
    redirected_to: dict | None = None
    closed: bool = False
    log: list[dict] = field(default_factory=list)   # transcript in the chat handler format


class WebimEmulator:
    def __init__(self, token: str = "test-token", private_key: str | None = None):
        self.token = token
        self.private_key = private_key
        self.calls: list[dict] = []          # every API call of the bot: {"method", "body", "status", "answer"}
        self.chats: dict[int, EmuChat] = {}
        self._next_chat = 1000
        self.on_call = None                  # optional callback(call) for the CLI
        self.missing_deps: set[str] = set()  # dep_key values that answer department-not-found
        self.app = self._build_app()

    # ------------------------------------------------------------------ the Webim API (bot → Webim)
    def _build_app(self) -> FastAPI:
        app = FastAPI(title="Webim emulator")

        @app.post("/api/bot/v2/{method}")
        async def api(method: str, request: Request):
            auth = request.headers.get("authorization", "")
            try:
                body = json.loads(await request.body() or b"{}")
            except ValueError:
                return self._answer(method, {}, 400, {"error": "incorrect-request"})
            if not auth:
                return self._answer(method, body, 403, {"error": "unauthorized"})
            if auth != f"Token {self.token}":
                return self._answer(method, body, 403, {"error": "unauthorized"})
            handler = {"send_message": self._send_message, "redirect_chat": self._redirect,
                       "close_chat": self._close}.get(method)
            if handler is None:
                return self._answer(method, body, 400, {"error": "method-not-found"})
            status, answer = handler(body)
            return self._answer(method, body, status, answer)

        return app

    def _answer(self, method: str, body: dict, status: int, answer: dict) -> JSONResponse:
        call = {"method": method, "body": body, "status": status, "answer": answer, "ts": time.time()}
        self.calls.append(call)
        if self.on_call:
            self.on_call(call)
        return JSONResponse(answer, status_code=status)

    def _chat_for(self, body: dict) -> EmuChat | None:
        try:
            ch = self.chats.get(int(body.get("chat_id")))
        except (TypeError, ValueError):
            return None
        return ch if ch and ch.on_bot and not ch.closed else None

    def _send_message(self, body: dict) -> tuple[int, dict]:
        msg = body.get("message")
        if not isinstance(msg, dict) or "chat_id" not in body:
            return 200, {"error": "incorrect-request", "desc": "message and chat_id are required"}
        ch = self._chat_for(body)
        if ch is None:
            return 200, {"error": "chat-not-found"}
        kind = msg.get("kind")
        if kind in ("operator", "for_operator"):
            if not isinstance(msg.get("text"), str) or not msg["text"]:
                return 200, {"error": "incorrect-request"}
            if kind == "for_operator":  # not documented for bots: the emulator accepts it and logs it as a note
                ch.log.append({"kind": "for_operator", "message": msg["text"], "created_at": _now()})
            else:
                ch.log.append({"kind": "operator", "message": msg["text"], "created_at": _now(), "operator_id": 1})
        elif kind == "keyboard":
            rows = msg.get("buttons")
            if not isinstance(rows, list) or not rows or not all(isinstance(r, list) and r for r in rows):
                return 200, {"error": "incorrect-buttons"}
            for r in rows:
                for b in r:
                    bid = str(b.get("id", "")) if isinstance(b, dict) else ""
                    if not bid or len(bid) > 24 or set(bid) - BUTTON_ID_CHARS or not b.get("text"):
                        return 200, {"error": "incorrect-buttons"}
            ch.log.append({"kind": "keyboard", "message": json.dumps(rows, ensure_ascii=False),
                           "created_at": _now()})
        elif kind == "file_operator":
            data = msg.get("data") or {}
            if not all(data.get(k) for k in ("url", "name", "media_type")) or "." not in data["name"]:
                return 200, {"error": "incorrect-request"}
            ch.log.append({"kind": "file_operator", "message": data["url"], "created_at": _now()})
        else:
            return 200, {"error": "message-not-created"}
        return 200, {"result": "ok"}

    def _redirect(self, body: dict) -> tuple[int, dict]:
        if "operator_id" in body and "dep_key" in body:
            return 200, {"error": "incorrect-request", "desc": "operator_id and dep_key together"}
        if "allow_redirect_to_offline_dep" in body and "allow_redirect_to_invisible_dep" in body:
            return 200, {"error": "incorrect-request"}
        ch = self._chat_for(body)
        if ch is None:
            return 200, {"error": "chat-not-found"}
        dep = body.get("dep_key")
        if dep is not None and dep in self.missing_deps:
            return 200, {"error": "department-not-found"}
        target = {k: body[k] for k in ("operator_id", "dep_key") if k in body} or {"queue": "general"}
        ch.on_bot, ch.redirected_to = False, target
        ch.log.append({"kind": "info", "message": f"Чат переведён: {target}", "created_at": _now()})
        return 200, {"result": "ok"}

    def _close(self, body: dict) -> tuple[int, dict]:
        ch = self._chat_for(body)
        if ch is None:
            return 200, {"error": "chat-not-found"}
        ch.closed = True
        return 200, {"result": "ok"}

    # ------------------------------------------------------------------ events (Webim → bot)
    def new_chat_id(self) -> int:
        self._next_chat += 1
        return self._next_chat

    def bot_messages(self, chat_id: int | None = None) -> list[dict]:
        """send_message calls that Webim accepted, in order."""
        return [c["body"]["message"] for c in self.calls if c["method"] == "send_message"
                and c["answer"].get("result") == "ok"
                and (chat_id is None or int(c["body"]["chat_id"]) == int(chat_id))]

    def texts(self, chat_id: int | None = None) -> list[str]:
        return [m["text"] for m in self.bot_messages(chat_id) if m.get("kind") == "operator"]

    def calls_of(self, method: str) -> list[dict]:
        return [c for c in self.calls if c["method"] == method]


class Driver:
    """Sends events to the bot over HTTP (a URL, or an ASGI app through httpx.ASGITransport in tests)."""

    def __init__(self, emu: WebimEmulator, bot_url: str, transport: httpx.AsyncBaseTransport | None = None,
                 handler_url: str | None = None):
        self.emu, self.bot_url, self.transport = emu, bot_url, transport
        self.handler_url = handler_url   # e.g. http://bot/webim/handler/{event}/<secret>

    async def _post(self, update: dict) -> httpx.Response:
        async with httpx.AsyncClient(transport=self.transport, timeout=15) as c:
            return await c.post(self.bot_url, json=update, headers={
                "X-Bot-API-Dialect": "Webim Standard", "X-Bot-API-Version": "2.0", "X-Webim-Version": "emulator"})

    async def new_chat(self, messages: list[str] | None = None, fields: dict | None = None,
                       chat_id: int | None = None) -> tuple[int, httpx.Response]:
        cid = chat_id or self.emu.new_chat_id()
        ch = self.emu.chats.get(cid) or EmuChat(cid, uuid.uuid4().hex)
        ch.on_bot, ch.closed = True, False
        self.emu.chats[cid] = ch
        msgs = []
        for t in messages or []:
            m = {"id": uuid.uuid4().hex, "kind": "visitor", "text": t}
            ch.log.append({"kind": "visitor", "message": t, "created_at": _now()})
            msgs.append(m)
        update = {"event": "new_chat", "chat": {"id": cid},
                  "visitor": {"id": ch.visitor_id, "channel": None, "fields": fields or {}}, "messages": msgs}
        return cid, await self._post(update)

    async def visitor_says(self, chat_id: int, text: str, msg_id: str | None = None) -> httpx.Response:
        ch = self.emu.chats[chat_id]
        ch.log.append({"kind": "visitor", "message": text, "created_at": _now()})
        return await self._post({"event": "new_message", "chat_id": chat_id,
                                 "message": {"id": msg_id or uuid.uuid4().hex, "kind": "visitor", "text": text}})

    async def click(self, chat_id: int, n: int) -> httpx.Response:
        """Press the n-th button (1-based) of the last keyboard the bot sent."""
        boards = [m for m in self.emu.bot_messages(chat_id) if m.get("kind") == "keyboard"]
        flat = [b for row in boards[-1]["buttons"] for b in row]
        b = flat[n - 1]
        ch = self.emu.chats[chat_id]
        ch.log.append({"kind": "keyboard_response", "message": b["text"], "created_at": _now()})
        return await self._post({"event": "new_message", "chat_id": chat_id, "message": {
            "id": uuid.uuid4().hex, "kind": "keyboard_response",
            "data": {"button": {"id": b["id"], "text": b["text"]}, "request": {"messageId": uuid.uuid4().hex}}}})

    async def send_file(self, chat_id: int, name: str = "scan.pdf") -> list[httpx.Response]:
        mid = uuid.uuid4().hex
        out = []
        for state, progress in (("upload", 50), ("ready", None)):
            data: dict[str, Any] = {"id": "f1", "state": state, "size": 560, "url": f"https://files.example/{name}"}
            if progress is not None:
                data["progress"] = progress
            else:
                data.update(name=name, media_type="application/pdf")
            out.append(await self._post({"event": "new_message", "chat_id": chat_id,
                                         "message": {"id": mid, "kind": "file_visitor", "data": data}}))
        return out

    async def raw(self, update: dict) -> httpx.Response:
        return await self._post(update)

    # chat event handlers (form-urlencoded, like Webim)
    def _chat_payload(self, chat_id: int, operator: dict | None = None, start_page: str | None = None) -> dict:
        ch = self.emu.chats[chat_id]
        return {"id": chat_id, "locale": "ru", "created_at": _now(), "department_key": "sales",
                "start_page": {"url": start_page} if start_page else None,
                "visitor": {"id": ch.visitor_id, "fields": {}},
                "operator": operator or {"id": 240557, "name": "Анна", "email": "anna@example.com"},
                "messages": list(ch.log),
                "visit_session": {"ip": "192.0.2.1", "landing_page": {"url": start_page} if start_page else None}}

    async def handler(self, event: str, chat: dict) -> httpx.Response:
        raw = json.dumps(chat, ensure_ascii=False)
        form = {"chat": raw}
        if self.emu.private_key:
            form["crc"] = hashlib.md5((raw + self.emu.private_key).encode()).hexdigest()
        async with httpx.AsyncClient(transport=self.transport, timeout=15) as c:
            return await c.post(self.handler_url.format(event=event), content=urlencode(form),
                                headers={"Content-Type": "application/x-www-form-urlencoded"})

    async def chat_started(self, chat_id: int, page_url: str) -> httpx.Response:
        return await self.handler("chat_started", self._chat_payload(chat_id, start_page=page_url))

    async def operator_says(self, chat_id: int, text: str, operator_id: int = 240557) -> None:
        """A person answers in the Webim operator panel (the bot does not get it: it is in the transcript only)."""
        self.emu.chats[chat_id].log.append({"kind": "operator", "message": text, "created_at": _now(),
                                            "operator_id": operator_id})

    async def chat_closed(self, chat_id: int) -> httpx.Response:
        self.emu.chats[chat_id].closed = True
        return await self.handler("chat_closed", self._chat_payload(chat_id))


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


# ---------------------------------------------------------------------- CLI
def _print_call(call: dict) -> None:
    b, m = call["body"], call["body"].get("message") or {}
    ok = "ok" if call["answer"].get("result") == "ok" else f"ERROR {call['answer']}"
    if call["method"] == "send_message" and m.get("kind") in ("operator", "for_operator"):
        tag = "БОТ" if m["kind"] == "operator" else "ЗАМЕТКА ОПЕРАТОРУ"
        print(f"\n[{tag}] ({ok})\n{m.get('text')}")
    elif call["method"] == "send_message" and m.get("kind") == "keyboard":
        flat = [x["text"] for row in m.get("buttons", []) for x in row]
        print("[КНОПКИ] " + " | ".join(f"{i + 1}) {t}" for i, t in enumerate(flat)) + f"  ({ok})")
    else:
        print(f"[WEBIM API] {call['method']} {json.dumps(b, ensure_ascii=False)} → {ok}")
    sys.stdout.flush()


def main() -> None:
    p = argparse.ArgumentParser(description="Webim emulator: type as the visitor, see what Webim receives.")
    p.add_argument("--bot-url", required=True, help="bot URL as set in Webim, e.g. "
                   "http://127.0.0.1:8080/webim/webhook/<secret>")
    p.add_argument("--handler-url", default=None, help="chat event handler URL with {event}, e.g. "
                   "http://127.0.0.1:8080/webim/handler/{event}/<secret>")
    p.add_argument("--token", default="test-token", help="WEBIM_BOT_TOKEN of the bot server")
    p.add_argument("--port", type=int, default=8799, help="port of the emulated Webim API")
    p.add_argument("--page-url", default="https://store.softline.ru/kaspersky/", help="start page for chat_started")
    a = p.parse_args()

    import uvicorn  # noqa: PLC0415

    emu = WebimEmulator(token=a.token)
    emu.on_call = _print_call
    server = uvicorn.Server(uvicorn.Config(emu.app, host="127.0.0.1", port=a.port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    drv = Driver(emu, a.bot_url, handler_url=a.handler_url)
    print(f"Webim API emulator: http://127.0.0.1:{a.port} (bot server needs WEBIM_API_BASE=http://127.0.0.1:{a.port}"
          f" and WEBIM_BOT_TOKEN={a.token})")
    print("Type as the visitor. Commands: /click N, /file, /operator TEXT, /close, /new, /quit")

    async def run():
        cid, r = await drv.new_chat()
        print(f"[WEBIM] new_chat {cid} → bot HTTP {r.status_code} {r.text}")
        if a.handler_url:
            await drv.chat_started(cid, a.page_url)
        loop = asyncio.get_running_loop()
        while True:
            line = (await loop.run_in_executor(None, sys.stdin.readline))
            if not line:
                break
            line = line.strip()
            if not line:
                continue
            if line == "/quit":
                break
            if line == "/new":
                cid, r = await drv.new_chat()
                print(f"[WEBIM] new_chat {cid} → bot HTTP {r.status_code}")
                continue
            if line.startswith("/click"):
                r = await drv.click(cid, int(line.split()[1]))
            elif line == "/file":
                await drv.send_file(cid)
                continue
            elif line.startswith("/operator "):
                await drv.operator_says(cid, line[len("/operator "):])
                print("[WEBIM] operator message added to the transcript")
                continue
            elif line == "/close":
                if not a.handler_url:
                    print("no --handler-url: chat_closed is not sent")
                    continue
                r = await drv.chat_closed(cid)
                print(f"[WEBIM] chat_closed → {r.status_code} {r.text}")
                continue
            else:
                r = await drv.visitor_says(cid, line)
            print(f"[WEBIM] event → bot HTTP {r.status_code} {r.text}")
            if emu.chats[cid].redirected_to:
                print(f"[WEBIM] chat {cid} is with the operators now: {emu.chats[cid].redirected_to}")

    asyncio.run(run())


if __name__ == "__main__":
    main()
