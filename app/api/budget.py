"""Daily spend cap of the model: env DAILY_BUDGET_RUB (default 0 = off).

The cost of each finished turn goes into `turn_costs` (app/api/turn_hooks.py). When the cost of the current Moscow
day passes the cap, the model client is wrapped by BudgetLLM: every call raises LLMError, so the agent answers in its
code-only mode (the same path as a model outage: code answers, a hand-off where code has no answer). The manager
screen shows a red notice from GET /api/manager/stats (field `budget`).
"""
from __future__ import annotations

import os
import time
from typing import Any

from app.api import opsdb

OVER_TEXT = "дневной лимит расходов на модель исчерпан"


def limit_rub() -> float:
    try:
        return max(0.0, float(os.getenv("DAILY_BUDGET_RUB", "0") or 0))
    except ValueError:
        return 0.0


def spent_today(st: Any, now: float | None = None) -> float:
    got = opsdb.rows(st, "SELECT COALESCE(SUM(cost_rub), 0) AS s FROM turn_costs WHERE ts>=?",
                     (opsdb.msk_day_start(now),))
    return float(got[0]["s"] or 0.0)


def over(st: Any) -> bool:
    lim = limit_rub()
    return lim > 0 and spent_today(st) >= lim


def status(st: Any) -> dict:
    lim = limit_rub()
    spent = spent_today(st)
    return {"limit_rub": lim, "spent_today_rub": round(spent, 4), "over": bool(lim > 0 and spent >= lim),
            "on": lim > 0}


def record(st: Any, dialog_id: str | None, usage: dict, ms: int | None, model: str | None, path: str | None) -> None:
    usage = usage or {}
    opsdb.execute(st, "INSERT INTO turn_costs(dialog_id, ts, ms, calls, tokens_in, tokens_out, cost_rub, provider, "
                      "model, path) VALUES (?,?,?,?,?,?,?,?,?,?)",
                  (dialog_id, time.time(), int(ms or 0), int(usage.get("calls") or 0), int(usage.get("tokens_in") or 0),
                   int(usage.get("tokens_out") or 0), float(usage.get("cost_rub") or 0.0),
                   str(usage.get("provider") or ""), str(model or ""), str(path or "")))


class BudgetLLM:
    """Proxy of the model client: forwards everything; a call raises LLMError while the day is over the cap."""

    def __init__(self, inner: Any, store: Any):
        object.__setattr__(self, "_inner", inner)
        object.__setattr__(self, "_store", store)
        if callable(getattr(inner, "chat_stream", None)):
            object.__setattr__(self, "chat_stream", self._chat_stream)

    def _check(self) -> None:
        if over(self._store):
            from app.agent.llm import LLMError  # noqa: PLC0415
            raise LLMError(OVER_TEXT)

    async def chat(self, messages, tools=None, **kw):
        self._check()
        return await self._inner.chat(messages, tools=tools, **kw)

    async def _chat_stream(self, messages, tools=None, **kw):
        self._check()
        return await self._inner.chat_stream(messages, tools=tools, **kw)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(self._inner, name, value)


def ensure_guard(agent: Any) -> None:
    """Wrap agent.llm once, only when the cap is on (tests that set attributes on the fake keep working)."""
    if limit_rub() <= 0 or isinstance(getattr(agent, "llm", None), BudgetLLM):
        return
    agent.llm = BudgetLLM(agent.llm, agent.store)
    contours = getattr(agent, "contours", None)
    if contours is not None:  # the ru contour has the same daily cap
        contours.wrap_ru = lambda inner: BudgetLLM(inner, agent.store)
        if contours._ru is not None:
            contours._ru = BudgetLLM(contours._ru, agent.store)
