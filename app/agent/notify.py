"""Manager notice in Telegram on a hand-off.

On when TELEGRAM_BOT_TOKEN and TELEGRAM_MANAGER_CHAT_ID are set. One message per hand-off: the reason,
the server summary (masked text only) and a link to the dialog on the manager screen
(PUBLIC_BASE_URL + /manager.html#dialog=<id>). The send runs in the background with a timeout
(TELEGRAM_TIMEOUT_S, default 5 s). A failure is logged and never breaks the client's turn.
The token never goes into a log line.
"""
from __future__ import annotations

import asyncio
import logging
import os
from typing import Any, Awaitable, Callable

from app.agent.pii import mask_pii
from app.agent.policy import HANDOFF_LABELS

log = logging.getLogger("podbor.notify")

Transport = Callable[[str, dict, float], Awaitable[Any]]


async def _httpx_post(url: str, payload: dict, timeout: float) -> Any:
    import httpx  # noqa: PLC0415  (only when the notice is on)

    async with httpx.AsyncClient(timeout=timeout) as client:
        r = await client.post(url, json=payload)
        r.raise_for_status()
        return r.json()


def dialog_link(dialog_id: str, base: str | None = None) -> str:
    base = (base if base is not None else os.getenv("PUBLIC_BASE_URL", "")).rstrip("/")
    return f"{base}/manager.html#dialog={dialog_id}"


class TelegramNotifier:
    def __init__(self, token: str | None, chat_id: str | None, base_url: str | None = None,
                 transport: Transport | None = None, timeout: float | None = None):
        self.token, self.chat_id = token or "", chat_id or ""
        self.base_url = base_url
        self.transport = transport or _httpx_post
        self.timeout = timeout or float(os.getenv("TELEGRAM_TIMEOUT_S", "5"))
        self._tasks: set[asyncio.Task] = set()
        self.sent = 0
        self.failed = 0

    @classmethod
    def from_env(cls, transport: Transport | None = None) -> "TelegramNotifier":
        return cls(os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_MANAGER_CHAT_ID"),
                   os.getenv("PUBLIC_BASE_URL"), transport)

    @property
    def enabled(self) -> bool:
        return bool(self.token and self.chat_id)

    def text(self, dialog_id: str, code: str, summary: str) -> str:
        head = f"Диалог ждёт оператора: {HANDOFF_LABELS.get(code, code)}"
        body = mask_pii(summary or "")[:3000]
        return f"{head}\n{body}\n{dialog_link(dialog_id, self.base_url)}"

    async def send(self, dialog_id: str, code: str, summary: str, on_sent: Callable[[], Any] | None = None) -> bool:
        if not self.enabled:
            return False
        url = f"https://api.telegram.org/bot{self.token}/sendMessage"
        payload = {"chat_id": self.chat_id, "text": self.text(dialog_id, code, summary),
                   "disable_web_page_preview": True}
        try:
            await asyncio.wait_for(self.transport(url, payload, self.timeout), timeout=self.timeout + 1)
            self.sent += 1
            if on_sent is not None:
                try:
                    on_sent()
                except Exception as e:  # noqa: BLE001  the mark is a convenience
                    log.warning("telegram mark failed dialog=%s: %s", dialog_id, type(e).__name__)
            return True
        except Exception as e:  # noqa: BLE001  a notice must never break the turn
            self.failed += 1
            log.warning("telegram notice failed dialog=%s: %s", dialog_id, type(e).__name__)
            return False

    async def send_text(self, text: str) -> tuple[bool, str]:
        """Send one plain text to the manager chat (the self-test). Returns (sent, reason); never raises.
        The reason never holds the token."""
        if not self.enabled:
            return False, "not configured: TELEGRAM_BOT_TOKEN / TELEGRAM_MANAGER_CHAT_ID not set"
        url = f"https://api.telegram.org/bot{self.token}/sendMessage"
        payload = {"chat_id": self.chat_id, "text": text, "disable_web_page_preview": True}
        try:
            await asyncio.wait_for(self.transport(url, payload, self.timeout), timeout=self.timeout + 1)
        except Exception as e:  # noqa: BLE001  report the type only: a message may hold the URL with the token
            self.failed += 1
            log.warning("telegram self-test failed: %s", type(e).__name__)
            return False, f"send failed: {type(e).__name__}"
        self.sent += 1
        return True, "ok"

    def notify(self, dialog_id: str, code: str, summary: str,
               on_sent: Callable[[], Any] | None = None) -> asyncio.Task | None:
        """Start the send in the background; return the task (tests may await it)."""
        if not self.enabled:
            return None
        try:
            task = asyncio.get_running_loop().create_task(self.send(dialog_id, code, summary, on_sent))
        except RuntimeError:  # no running loop (a sync caller): skip, the manager queue still has the dialog
            return None
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def drain(self) -> None:
        if self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)
