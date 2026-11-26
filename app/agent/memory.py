"""Per-dialog state in SQLite: messages, slots, seen ids, steps, usage, status, drafts, КП.

Slots are updated from the fields of the tool calls (quantity, line_id, edition, term...) and
from the optional `slots` object of the final answer (need, budget, platform). The trace shows
both, because each tool call is a step and each answer is a message.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from app.agent.checker import Seen

SCHEMA = """
CREATE TABLE IF NOT EXISTS dialogs (
  id TEXT PRIMARY KEY, created REAL, updated REAL, status TEXT DEFAULT 'open', page_url TEXT,
  slots TEXT DEFAULT '{}', seen TEXT DEFAULT '', picks TEXT DEFAULT '{}', summary TEXT DEFAULT '',
  usage TEXT DEFAULT '{}', draft TEXT, handoff_reason TEXT, handoff_summary TEXT,
  manager_replied INTEGER DEFAULT 0, turns INTEGER DEFAULT 0, busy_ms INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT, dialog_id TEXT, ts REAL, role TEXT, content TEXT,
  masked TEXT, meta TEXT
);
CREATE TABLE IF NOT EXISTS steps (
  id INTEGER PRIMARY KEY AUTOINCREMENT, dialog_id TEXT, ts REAL, turn INTEGER, n INTEGER, tool TEXT,
  args TEXT, result_summary TEXT, result_size INTEGER, ms INTEGER, tokens_in INTEGER, tokens_out INTEGER,
  cost_rub REAL
);
CREATE TABLE IF NOT EXISTS kps (
  id TEXT PRIMARY KEY, dialog_id TEXT, ts REAL, path TEXT, items TEXT, status TEXT DEFAULT 'draft'
);
CREATE TABLE IF NOT EXISTS unanswered (
  id INTEGER PRIMARY KEY AUTOINCREMENT, dialog_id TEXT, ts REAL, question TEXT
);
CREATE INDEX IF NOT EXISTS ix_msg ON messages(dialog_id);
CREATE INDEX IF NOT EXISTS ix_steps ON steps(dialog_id);
"""


def _j(x: Any) -> str:
    return json.dumps(x, ensure_ascii=False, default=str)


class DialogStore:
    """Small synchronous store; one connection guarded by a lock."""

    def __init__(self, path: str | Path = "var/dialogs.sqlite", keep_last: int = 8, summary_chars: int = 1500):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.lock = threading.Lock()
        self.keep_last = keep_last
        self.summary_chars = summary_chars

    def _exec(self, sql: str, params: tuple = ()) -> sqlite3.Cursor:
        with self.lock:
            cur = self.db.execute(sql, params)
            self.db.commit()
            return cur

    def _rows(self, sql: str, params: tuple = ()) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, params).fetchall()]

    # dialogs
    def create(self, dialog_id: str | None = None, page_url: str | None = None) -> str:
        did = dialog_id or uuid.uuid4().hex[:12]
        now = time.time()
        self._exec("INSERT OR IGNORE INTO dialogs(id, created, updated, page_url) VALUES (?,?,?,?)",
                   (did, now, now, page_url))
        return did

    def get(self, dialog_id: str) -> dict | None:
        rows = self._rows("SELECT * FROM dialogs WHERE id=?", (dialog_id,))
        if not rows:
            return None
        d = rows[0]
        for k in ("slots", "picks", "usage"):
            d[k] = json.loads(d[k] or "{}")
        d["draft"] = json.loads(d["draft"]) if d["draft"] else None
        d.pop("seen", None)
        return d

    def touch(self, dialog_id: str, page_url: str | None = None, add_ms: int = 0, turn: bool = False) -> None:
        self._exec("UPDATE dialogs SET updated=?, page_url=COALESCE(?, page_url), busy_ms=busy_ms+?, "
                   "turns=turns+? WHERE id=?", (time.time(), page_url, add_ms, 1 if turn else 0, dialog_id))

    def list_dialogs(self, status: str | None = None, limit: int = 200) -> list[dict]:
        sql = "SELECT id, created, updated, status, page_url, handoff_reason, turns, usage, draft IS NOT NULL AS has_draft FROM dialogs"
        params: tuple = ()
        if status:
            sql += " WHERE status=?"
            params = (status,)
        rows = self._rows(sql + " ORDER BY updated DESC LIMIT ?", params + (limit,))
        for r in rows:
            r["usage"] = json.loads(r["usage"] or "{}")
            r["has_draft"] = bool(r["has_draft"])
        return rows

    def update_slots(self, dialog_id: str, slots: dict) -> dict:
        cur = self.get(dialog_id)["slots"]
        for k, v in (slots or {}).items():
            if v is not None and v != "":
                cur[k] = v
        self._exec("UPDATE dialogs SET slots=? WHERE id=?", (_j(cur), dialog_id))
        return cur

    def get_seen(self, dialog_id: str) -> Seen:
        rows = self._rows("SELECT seen FROM dialogs WHERE id=?", (dialog_id,))
        return Seen.from_json(rows[0]["seen"] if rows else None)

    def save_seen(self, dialog_id: str, seen: Seen) -> None:
        self._exec("UPDATE dialogs SET seen=? WHERE id=?", (seen.to_json(), dialog_id))

    def save_picks(self, dialog_id: str, picks: dict) -> None:
        self._exec("UPDATE dialogs SET picks=? WHERE id=?", (_j(picks), dialog_id))

    def set_status(self, dialog_id: str, status: str, reason: str | None = None, summary: str | None = None) -> None:
        self._exec("UPDATE dialogs SET status=?, handoff_reason=COALESCE(?, handoff_reason), "
                   "handoff_summary=COALESCE(?, handoff_summary), updated=? WHERE id=?",
                   (status, reason, summary, time.time(), dialog_id))

    def set_draft(self, dialog_id: str, draft: dict | None) -> None:
        self._exec("UPDATE dialogs SET draft=? WHERE id=?", (_j(draft) if draft else None, dialog_id))

    def mark_manager_replied(self, dialog_id: str) -> None:
        self._exec("UPDATE dialogs SET manager_replied=1 WHERE id=?", (dialog_id,))

    def add_usage(self, dialog_id: str, calls: int, tokens_in: int, tokens_out: int, cost_rub: float) -> dict:
        u = self.get(dialog_id)["usage"]
        u["calls"] = u.get("calls", 0) + calls
        u["tokens_in"] = u.get("tokens_in", 0) + tokens_in
        u["tokens_out"] = u.get("tokens_out", 0) + tokens_out
        u["cost_rub"] = u.get("cost_rub", 0.0) + cost_rub
        self._exec("UPDATE dialogs SET usage=? WHERE id=?", (_j(u), dialog_id))
        return u

    # messages
    def add_message(self, dialog_id: str, role: str, content: str, masked: str | None = None,
                    meta: dict | None = None) -> None:
        self._exec("INSERT INTO messages(dialog_id, ts, role, content, masked, meta) VALUES (?,?,?,?,?,?)",
                   (dialog_id, time.time(), role, content, masked, _j(meta or {})))

    def messages(self, dialog_id: str) -> list[dict]:
        rows = self._rows("SELECT ts, role, content, masked, meta FROM messages WHERE dialog_id=? ORDER BY id",
                          (dialog_id,))
        for r in rows:
            r["meta"] = json.loads(r["meta"] or "{}")
        return rows

    def history_for_model(self, dialog_id: str) -> tuple[str, list[dict]]:
        """Return (rolling summary of old turns, last `keep_last` messages in chat format)."""
        msgs = [m for m in self.messages(dialog_id) if m["role"] in ("user", "assistant", "manager")]
        old, recent = msgs[:-self.keep_last] if len(msgs) > self.keep_last else [], msgs[-self.keep_last:]
        summary = ""
        if old:
            parts = []
            for m in old:
                who = {"user": "Клиент", "assistant": "Агент", "manager": "Менеджер"}[m["role"]]
                text = (m["masked"] if m["role"] == "user" else m["content"]) or ""
                parts.append(f"{who}: {text[:200]}")
            summary = " | ".join(parts)[-self.summary_chars:]
            self._exec("UPDATE dialogs SET summary=? WHERE id=?", (summary, dialog_id))
        out = []
        for m in recent:
            if m["role"] == "user":
                out.append({"role": "user", "content": m["masked"] or m["content"]})
            elif m["role"] == "manager":
                out.append({"role": "assistant", "content": f"[менеджер] {m['content']}"})
            else:
                cards = m["meta"].get("cards") or []
                extra = f"\n[карточки в ответе: {', '.join(cards)}]" if cards else ""
                out.append({"role": "assistant", "content": m["content"] + extra})
        return summary, out

    # steps
    def add_step(self, dialog_id: str, turn: int, n: int, tool: str, args: dict, result_summary: str,
                 result_size: int = 0, ms: int = 0, tokens_in: int = 0, tokens_out: int = 0,
                 cost_rub: float = 0.0) -> None:
        self._exec("INSERT INTO steps(dialog_id, ts, turn, n, tool, args, result_summary, result_size, ms, "
                   "tokens_in, tokens_out, cost_rub) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                   (dialog_id, time.time(), turn, n, tool, _j(args), result_summary, result_size, ms,
                    tokens_in, tokens_out, cost_rub))

    def steps(self, dialog_id: str) -> list[dict]:
        rows = self._rows("SELECT turn, n, tool, args, result_summary, result_size, ms, tokens_in, tokens_out, "
                          "cost_rub, ts FROM steps WHERE dialog_id=? ORDER BY id", (dialog_id,))
        for r in rows:
            r["args"] = json.loads(r["args"] or "{}")
        return rows

    # КП
    def add_kp(self, dialog_id: str, path: str, items: list[dict]) -> str:
        kp_id = uuid.uuid4().hex[:10]
        self._exec("INSERT INTO kps(id, dialog_id, ts, path, items) VALUES (?,?,?,?,?)",
                   (kp_id, dialog_id, time.time(), path, _j(items)))
        return kp_id

    def get_kp(self, kp_id: str) -> dict | None:
        rows = self._rows("SELECT * FROM kps WHERE id=?", (kp_id,))
        if not rows:
            return None
        rows[0]["items"] = json.loads(rows[0]["items"])
        return rows[0]

    def kps(self, status: str | None = None) -> list[dict]:
        if status:
            return self._rows("SELECT id, dialog_id, ts, status FROM kps WHERE status=? ORDER BY ts DESC", (status,))
        return self._rows("SELECT id, dialog_id, ts, status FROM kps ORDER BY ts DESC")

    def approve_kp(self, kp_id: str) -> None:
        self._exec("UPDATE kps SET status='approved' WHERE id=?", (kp_id,))

    # unanswered questions
    def log_unanswered(self, dialog_id: str, question: str) -> None:
        self._exec("INSERT INTO unanswered(dialog_id, ts, question) VALUES (?,?,?)",
                   (dialog_id, time.time(), question))

    def unanswered(self, limit: int = 200) -> list[dict]:
        return self._rows("SELECT dialog_id, ts, question FROM unanswered ORDER BY id DESC LIMIT ?", (limit,))

    def stats(self) -> dict:
        rows = self._rows("SELECT status, usage, turns, busy_ms, manager_replied FROM dialogs")
        n = len(rows)
        handoff = sum(1 for r in rows if r["status"] == "handoff" or r["manager_replied"])
        usage = [json.loads(r["usage"] or "{}") for r in rows]
        turns = sum(r["turns"] for r in rows)
        active = [r for r in rows if r["turns"]]
        return {
            "dialogs": n,
            "handoff": handoff,
            "handoff_share": round(handoff / n, 3) if n else 0.0,
            "closed_without_manager": sum(1 for r in active if r["status"] != "handoff" and not r["manager_replied"]),
            "turns": turns,
            "avg_turn_ms": int(sum(r["busy_ms"] for r in rows) / turns) if turns else 0,
            "calls": sum(u.get("calls", 0) for u in usage),
            "tokens_in": sum(u.get("tokens_in", 0) for u in usage),
            "tokens_out": sum(u.get("tokens_out", 0) for u in usage),
            "cost_rub": sum(u.get("cost_rub", 0.0) for u in usage),
            "avg_cost_rub_per_dialog": (sum(u.get("cost_rub", 0.0) for u in usage) / len(active)) if active else 0.0,
        }
