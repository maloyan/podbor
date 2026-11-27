"""Tables of the pilot features in the dialog database (created here, so app/agent/memory.py stays as it is).

- app_settings: server settings that the manager screen switches (the review mode).
- review_log: one row per agent answer that waited for a manager (review mode, app/api/review.py).
- turn_costs: model calls, tokens and cost of each finished turn (daily budget, CSV export, cost line).
- copilot_drafts: the draft reply for the manager after a hand-off (app/api/copilot.py).
"""
from __future__ import annotations

import datetime as dt
import json
import time
from typing import Any

SQL = """
CREATE TABLE IF NOT EXISTS app_settings (key TEXT PRIMARY KEY, value TEXT, updated REAL, author TEXT);
CREATE TABLE IF NOT EXISTS review_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT, dialog_id TEXT, created REAL, decided REAL, outcome TEXT DEFAULT 'pending',
  author TEXT, reason TEXT, flagged INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS turn_costs (
  id INTEGER PRIMARY KEY AUTOINCREMENT, dialog_id TEXT, ts REAL, ms INTEGER, calls INTEGER, tokens_in INTEGER,
  tokens_out INTEGER, cost_rub REAL, provider TEXT, model TEXT, path TEXT
);
CREATE TABLE IF NOT EXISTS copilot_drafts (
  dialog_id TEXT, handoff_key TEXT, status TEXT, text TEXT, source TEXT, code TEXT, created REAL,
  PRIMARY KEY (dialog_id, handoff_key)
);
CREATE TABLE IF NOT EXISTS dialog_contour (dialog_id TEXT PRIMARY KEY, contour TEXT, requested TEXT, note TEXT,
  created REAL);
CREATE TABLE IF NOT EXISTS msg_feedback (
  dialog_id TEXT, msg_ts REAL, helpful INTEGER, ts REAL, PRIMARY KEY (dialog_id, msg_ts)
);
CREATE TABLE IF NOT EXISTS buy_clicks (id INTEGER PRIMARY KEY AUTOINCREMENT, dialog_id TEXT, offer_id TEXT, ts REAL);
CREATE INDEX IF NOT EXISTS ix_review_dialog ON review_log(dialog_id);
CREATE INDEX IF NOT EXISTS ix_turn_costs_ts ON turn_costs(ts);
"""

MSK = dt.timezone(dt.timedelta(hours=3), "MSK")


def ready(st: Any) -> None:
    """Create the tables once per store object."""
    if getattr(st, "_ops_ready", False):
        return
    with st.lock:
        st.db.executescript(SQL)
        st.db.commit()
    st._ops_ready = True


def rows(st: Any, sql: str, params: tuple = ()) -> list[dict]:
    ready(st)
    with st.lock:
        cur = st.db.execute(sql, params)
        names = [c[0] for c in cur.description or []]
        return [dict(zip(names, tuple(r))) for r in cur.fetchall()]


def execute(st: Any, sql: str, params: tuple = ()) -> int:
    """Run one write; return lastrowid."""
    ready(st)
    with st.lock:
        cur = st.db.execute(sql, params)
        st.db.commit()
        return int(cur.lastrowid or 0)


def get_setting(st: Any, key: str) -> str | None:
    got = rows(st, "SELECT value FROM app_settings WHERE key=?", (key,))
    return got[0]["value"] if got else None


def set_setting(st: Any, key: str, value: str, author: str | None = None) -> None:
    execute(st, "INSERT OR REPLACE INTO app_settings(key, value, updated, author) VALUES (?,?,?,?)",
            (key, value, time.time(), author))


def last_assistant(st: Any, dialog_id: str) -> dict | None:
    """The newest agent message row of a dialog: {id, ts, content, meta (dict)}."""
    got = rows(st, "SELECT id, ts, content, meta FROM messages WHERE dialog_id=? AND role='assistant' "
                   "ORDER BY id DESC LIMIT 1", (dialog_id,))
    if not got:
        return None
    r = got[0]
    try:
        r["meta"] = json.loads(r["meta"] or "{}") or {}
    except ValueError:
        r["meta"] = {}
    return r


def update_meta(st: Any, message_id: int, meta: dict) -> None:
    execute(st, "UPDATE messages SET meta=? WHERE id=?", (json.dumps(meta, ensure_ascii=False, default=str), message_id))


def msk_day_start(now: float | None = None) -> float:
    t = dt.datetime.fromtimestamp(now if now is not None else time.time(), MSK)
    return t.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def msk_text(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, MSK).strftime("%d.%m.%Y %H:%M")
