"""Calls from the bot to Webim: Умный Бот 2.0 (External Bot API 2.0).

Source: https://webim.ru/kb/bots/smart-bot/v-2-0.html (read 2026-11-26).
- URL: https://{hostname}/api/bot/v2/{path}, hostname = {account}.webim.ru (cloud) or own host (hosted).
- Header: «Authorization: Token {token}», the token that Webim makes when the bot is saved.
- Methods used: send_message, redirect_chat, close_chat. All POST, JSON.
- Success = HTTP 200. Some errors also come with HTTP 200 as {"error": code, "desc": text}.
"""
from __future__ import annotations

import logging
import os
from typing import Any

import httpx

log = logging.getLogger("podbor.webim")


class WebimError(Exception):
    def __init__(self, method: str, code: str, status: int, desc: str = ""):
        super().__init__(f"{method}: {code} (HTTP {status}) {desc}".strip())
        self.method, self.code, self.status, self.desc = method, code, status, desc


class WebimClient:
    """base = env WEBIM_API_BASE (https://<account>.webim.ru), token = env WEBIM_BOT_TOKEN."""

    def __init__(self, base: str | None = None, token: str | None = None,
                 transport: httpx.AsyncBaseTransport | None = None, timeout: float = 10.0):
        self.base = (base if base is not None else os.getenv("WEBIM_API_BASE", "")).rstrip("/")
        self.token = token if token is not None else os.getenv("WEBIM_BOT_TOKEN", "")
        self.transport = transport
        self.timeout = timeout

    @property
    def configured(self) -> bool:
        return bool(self.base and self.token)

    async def call(self, method: str, body: dict) -> dict:
        if not self.configured:
            raise WebimError(method, "not-configured", 0, "WEBIM_API_BASE or WEBIM_BOT_TOKEN is empty")
        url = f"{self.base}/api/bot/v2/{method}"
        headers = {"Authorization": f"Token {self.token}"}
        last: Exception | None = None
        # one retry, only when no HTTP answer came (a repeat after an answer could post a message twice)
        for _ in range(2):
            try:
                async with httpx.AsyncClient(transport=self.transport, timeout=self.timeout) as c:
                    r = await c.post(url, json=body, headers=headers)
                break
            except httpx.TransportError as e:
                last = e
        else:
            raise WebimError(method, "network", 0, str(last))
        try:
            data: Any = r.json()
        except ValueError:
            data = {}
        if r.status_code != 200:
            code = data.get("error", "http-error") if isinstance(data, dict) else "http-error"
            raise WebimError(method, code, r.status_code, (data or {}).get("desc", "") if isinstance(data, dict) else "")
        if isinstance(data, dict) and data.get("error"):
            raise WebimError(method, str(data["error"]), 200, str(data.get("desc", "")))
        return data if isinstance(data, dict) else {}

    async def send_text(self, chat_id: int | str, text: str, kind: str = "operator") -> dict:
        return await self.call("send_message", {"chat_id": _int(chat_id), "message": {"kind": kind, "text": text}})

    async def send_keyboard(self, chat_id: int | str, rows: list[list[dict]]) -> dict:
        return await self.call("send_message", {"chat_id": _int(chat_id),
                                                "message": {"kind": "keyboard", "buttons": rows}})

    async def send_file(self, chat_id: int | str, url: str, name: str, media_type: str) -> dict:
        """Webim downloads the file from the URL itself (the bot cannot upload)."""
        return await self.call("send_message", {"chat_id": _int(chat_id), "message": {
            "kind": "file_operator", "data": {"url": url, "name": name, "media_type": media_type}}})

    async def redirect(self, chat_id: int | str, dep_key: str | None = None, operator_id: int | None = None) -> dict:
        """Only one of dep_key / operator_id; none of them = the general queue."""
        body: dict = {"chat_id": _int(chat_id)}
        if operator_id:
            body["operator_id"] = int(operator_id)
        elif dep_key:
            body["dep_key"] = dep_key
            if os.getenv("WEBIM_REDIRECT_OFFLINE_DEP") == "1":
                body["allow_redirect_to_offline_dep"] = True
        return await self.call("redirect_chat", body)

    async def close(self, chat_id: int | str) -> dict:
        return await self.call("close_chat", {"chat_id": _int(chat_id)})


def _int(chat_id: int | str) -> int | str:
    """Webim documents chat_id as Integer. Keep a non-numeric id as it is (the emulator accepts both)."""
    try:
        return int(chat_id)
    except (TypeError, ValueError):
        return chat_id
