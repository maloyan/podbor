"""Quiet client signals (the tables are created in app/api/opsdb.py):

- `msg_feedback`: one click per agent answer, «Ответ помог» / «Не помог» (the answer is the assistant message with
  that timestamp; a second click replaces the first). «Не помог» puts the dialog into the «проблемные» list.
- `buy_clicks`: a click on «Купить на Store» (dialog, offer id, time).
"""
from __future__ import annotations

import time
from typing import Any

from app.api import opsdb

BUY_ID_MAX = 64


def set_feedback(st: Any, dialog_id: str, msg_ts: float, helpful: bool) -> bool:
    """Store the click; False when the dialog has no agent message with this timestamp."""
    ok = any(m["role"] == "assistant" and abs(float(m["ts"] or 0) - float(msg_ts)) < 1e-3
             for m in st.messages(dialog_id))
    if not ok:
        return False
    opsdb.execute(st, "INSERT OR REPLACE INTO msg_feedback(dialog_id, msg_ts, helpful, ts) VALUES (?,?,?,?)",
                  (dialog_id, round(float(msg_ts), 6), 1 if helpful else 0, time.time()))
    return True


def feedback_of(st: Any, dialog_id: str) -> dict[float, bool]:
    return {round(r["msg_ts"], 6): bool(r["helpful"])
            for r in opsdb.rows(st, "SELECT msg_ts, helpful FROM msg_feedback WHERE dialog_id=?", (dialog_id,))}


def not_helpful_dialogs(st: Any) -> set[str]:
    return {r["dialog_id"] for r in opsdb.rows(st, "SELECT DISTINCT dialog_id FROM msg_feedback WHERE helpful=0")}


def log_buy_click(st: Any, dialog_id: str, offer_id: str) -> None:
    opsdb.execute(st, "INSERT INTO buy_clicks(dialog_id, offer_id, ts) VALUES (?,?,?)",
                  (dialog_id, str(offer_id)[:BUY_ID_MAX], time.time()))


def counts(st: Any) -> dict:
    fb = opsdb.rows(st, "SELECT helpful, count(*) AS n FROM msg_feedback GROUP BY helpful")
    by = {int(r["helpful"]): int(r["n"]) for r in fb}
    buys = opsdb.rows(st, "SELECT count(*) AS n FROM buy_clicks")
    return {"helpful": by.get(1, 0), "not_helpful": by.get(0, 0), "buy_clicks": int(buys[0]["n"]) if buys else 0}
