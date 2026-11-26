"""SQLite state of the Webim adapter: chat id → our dialog id, chat state, seen message ids, button ids,
and operator answers that wait for approval as knowledge base entries.

File: env WEBIM_DB_PATH (default var/webim.sqlite). A separate file, so the adapter never changes the schema
of var/dialogs.sqlite that the agent owns.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import uuid
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS chats (
  chat_id TEXT PRIMARY KEY, dialog_id TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'bot',
  visitor_id TEXT, page_url TEXT, created REAL, updated REAL,
  quick TEXT DEFAULT '[]', handoff_at REAL, handoff_question TEXT, sent TEXT DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS seen (msg_id TEXT PRIMARY KEY, chat_id TEXT, ts REAL);
CREATE TABLE IF NOT EXISTS buttons (chat_id TEXT, button_id TEXT, text TEXT, ts REAL,
  PRIMARY KEY (chat_id, button_id));
CREATE TABLE IF NOT EXISTS kb_drafts (
  id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id TEXT, dialog_id TEXT, question TEXT NOT NULL,
  answer TEXT NOT NULL, author TEXT, created REAL, status TEXT NOT NULL DEFAULT 'draft', kb_id INTEGER,
  UNIQUE (chat_id, question, answer)
);
"""

# chat states
BOT, OPERATOR, CLOSED = "bot", "operator", "closed"


class WebimState:
    def __init__(self, path: str | Path | None = None):
        self.path = str(path or os.getenv("WEBIM_DB_PATH", "var/webim.sqlite"))
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._db.executescript(SCHEMA)
            self._db.commit()

    def _exec(self, sql: str, args: tuple = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self._db.execute(sql, args)
            self._db.commit()
            return cur

    def _one(self, sql: str, args: tuple = ()) -> dict | None:
        with self._lock:
            r = self._db.execute(sql, args).fetchone()
        return dict(r) if r else None

    def _all(self, sql: str, args: tuple = ()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._db.execute(sql, args).fetchall()]

    # ---------------------------------------------------------------- chats
    def chat(self, chat_id: str | int) -> dict | None:
        r = self._one("SELECT * FROM chats WHERE chat_id=?", (str(chat_id),))
        if r:
            r["quick"] = json.loads(r["quick"] or "[]")
            r["sent"] = json.loads(r["sent"] or "[]")
        return r

    def ensure_chat(self, chat_id: str | int, visitor_id: str | None = None) -> tuple[dict, bool]:
        """(row, created). A new chat gets a fresh dialog id of our agent."""
        row = self.chat(chat_id)
        if row:
            if visitor_id and not row.get("visitor_id"):
                self._exec("UPDATE chats SET visitor_id=? WHERE chat_id=?", (visitor_id, str(chat_id)))
            return self.chat(chat_id), False
        now = time.time()
        dialog_id = f"webim-{chat_id}-{uuid.uuid4().hex[:6]}"
        self._exec("INSERT OR IGNORE INTO chats(chat_id, dialog_id, state, visitor_id, created, updated) "
                   "VALUES (?,?,?,?,?,?)", (str(chat_id), dialog_id, BOT, visitor_id, now, now))
        return self.chat(chat_id), True

    def set_state(self, chat_id: str | int, state: str) -> None:
        self._exec("UPDATE chats SET state=?, updated=? WHERE chat_id=?", (state, time.time(), str(chat_id)))

    def set_page_url(self, chat_id: str | int, url: str | None, only_if_empty: bool = True) -> None:
        if not url:
            return
        self.ensure_chat(chat_id)
        sql = "UPDATE chats SET page_url=? WHERE chat_id=?" + (" AND (page_url IS NULL OR page_url='')"
                                                               if only_if_empty else "")
        self._exec(sql, (url, str(chat_id)))

    def set_quick(self, chat_id: str | int, quick: list[str]) -> None:
        self._exec("UPDATE chats SET quick=? WHERE chat_id=?", (json.dumps(quick, ensure_ascii=False), str(chat_id)))

    def mark_handoff(self, chat_id: str | int, question: str | None) -> None:
        self._exec("UPDATE chats SET state=?, handoff_at=?, handoff_question=?, updated=? WHERE chat_id=?",
                   (OPERATOR, time.time(), question, time.time(), str(chat_id)))

    def remember_sent(self, chat_id: str | int, text: str, keep: int = 60) -> None:
        """Texts the bot sent: in a transcript they have kind=operator too, so we must tell them from people."""
        row = self.chat(chat_id)
        if not row:
            return
        sent = (row["sent"] + [text])[-keep:]
        self._exec("UPDATE chats SET sent=? WHERE chat_id=?", (json.dumps(sent, ensure_ascii=False), str(chat_id)))

    # ---------------------------------------------------------------- idempotency
    def first_time(self, msg_id: str, chat_id: str | int) -> bool:
        """True once per message id: Webim repeats a delivery after a timeout or a connection error."""
        cur = self._exec("INSERT OR IGNORE INTO seen(msg_id, chat_id, ts) VALUES (?,?,?)",
                         (msg_id, str(chat_id), time.time()))
        return cur.rowcount == 1

    # ---------------------------------------------------------------- buttons
    def save_buttons(self, chat_id: str | int, pairs: list[tuple[str, str]]) -> None:
        for bid, text in pairs:
            self._exec("INSERT OR REPLACE INTO buttons(chat_id, button_id, text, ts) VALUES (?,?,?,?)",
                       (str(chat_id), bid, text, time.time()))

    def button_text(self, chat_id: str | int, button_id: str) -> str | None:
        r = self._one("SELECT text FROM buttons WHERE chat_id=? AND button_id=?", (str(chat_id), button_id))
        return r["text"] if r else None

    # ---------------------------------------------------------------- operator answers → KB drafts
    def add_kb_draft(self, chat_id: str | int, dialog_id: str, question: str, answer: str,
                     author: str | None) -> int | None:
        cur = self._exec("INSERT OR IGNORE INTO kb_drafts(chat_id, dialog_id, question, answer, author, created) "
                         "VALUES (?,?,?,?,?,?)", (str(chat_id), dialog_id, question, answer, author, time.time()))
        return int(cur.lastrowid) if cur.rowcount == 1 else None

    def kb_drafts(self, status: str | None = "draft") -> list[dict]:
        if status:
            return self._all("SELECT * FROM kb_drafts WHERE status=? ORDER BY id DESC", (status,))
        return self._all("SELECT * FROM kb_drafts ORDER BY id DESC")

    def kb_draft(self, draft_id: int) -> dict | None:
        return self._one("SELECT * FROM kb_drafts WHERE id=?", (draft_id,))

    def set_kb_draft(self, draft_id: int, status: str, kb_id: int | None = None) -> None:
        self._exec("UPDATE kb_drafts SET status=?, kb_id=? WHERE id=?", (status, kb_id, draft_id))
