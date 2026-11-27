"""The model contour of a dialog: `cloud` (the default chain of env, the demo model) or `ru` (GigaChat, hosted in RF).

Why: the task owner said at the kick-off that client personal data may not go to a cloud model abroad. A juror picks
the contour on the stand; the choice is stored with the dialog at its first turn and never changes after that.

- `cloud`: the agent's own client (`Agent.llm`, the chain of `LLM_FALLBACKS`).
- `ru`: GigaChat alone, in a chain of one (breaker, provider name). The cloud client is never called for this
  dialog, not even as a fallback. When GigaChat fails, the turn goes to the code-only mode (`Agent._degraded`).
  Available only when `GIGACHAT_AUTH_KEY` is set.
- Env: `DEFAULT_CONTOUR` = cloud | ru (default cloud; `ru` without a key falls back to cloud).
- The loop calls `bind()` once per turn; it sets the context variable `CUR`, and `Agent._chat` reads it.
  The API sets `REQ` (the contour the client asked for) before the first turn of a dialog.
"""
from __future__ import annotations

import contextvars
import logging
import os
import time
from typing import Any, Callable

log = logging.getLogger("podbor.contour")

CLOUD, RU = "cloud", "ru"
NAMES = (CLOUD, RU)
LABELS = {CLOUD: "Облако (демо)", RU: "Россия"}
HINTS = {CLOUD: "точнее на сложном подборе", RU: "данные остаются в России: GigaChat"}

REQ: contextvars.ContextVar[str | None] = contextvars.ContextVar("podbor_contour_req", default=None)
CUR: contextvars.ContextVar[Any] = contextvars.ContextVar("podbor_contour_llm", default=None)

SQL = ("CREATE TABLE IF NOT EXISTS dialog_contour (dialog_id TEXT PRIMARY KEY, contour TEXT, requested TEXT, "
       "note TEXT, created REAL)")

_SHARED: dict[str, Any] = {}


def shared_gigachat(model: str | None = None) -> Any:
    """One GigaChat client per model for the whole process: its semaphore keeps the one-request-at-a-time limit of
    the key, also when the same key serves a chain fallback and the `ru` contour."""
    from app.agent.llm_gigachat import GigaChatClient  # noqa: PLC0415
    m = model or os.getenv("GIGACHAT_MODEL") or "GigaChat-2-Max"
    c = _SHARED.get(m)
    if c is None:
        c = _SHARED[m] = GigaChatClient(model=m)
    return c


def _ready(store: Any) -> None:
    if getattr(store, "_contour_ready", False):
        return
    with store.lock:
        store.db.execute(SQL)
        store.db.commit()
    store._contour_ready = True


def stored(store: Any, dialog_id: str) -> dict | None:
    _ready(store)
    with store.lock:
        cur = store.db.execute("SELECT contour, requested, note FROM dialog_contour WHERE dialog_id=?", (dialog_id,))
        r = cur.fetchone()
    return {"contour": r[0], "requested": r[1], "note": r[2]} if r else None


def contour_label(name: str | None) -> str:
    return LABELS.get(name or "", name or "")


class Contours:
    """The contours of one agent. `get_cloud` returns the current cloud client (it can be wrapped later by the
    budget guard); `ru` is an injected client (tests) or built from GigaChat when the key is set."""

    def __init__(self, get_cloud: Callable[[], Any], ru: Any = None):
        self.get_cloud = get_cloud
        self._ru = ru
        self.wrap_ru: Callable[[Any], Any] | None = None  # the budget guard wraps the ru client here

    def ru_ok(self) -> bool:
        return self._ru is not None or bool(os.getenv("GIGACHAT_AUTH_KEY", "").strip())

    def names(self) -> list[str]:
        return [CLOUD, RU] if self.ru_ok() else [CLOUD]

    def default(self) -> str:
        d = os.getenv("DEFAULT_CONTOUR", CLOUD).strip().lower()
        return d if d in self.names() else CLOUD

    def client(self, name: str) -> Any:
        if name == RU:
            if self._ru is None:
                from app.agent.failover import FailoverLLM  # noqa: PLC0415
                from app.agent.gate import Gate, GatedLLM, max_parallel_for  # noqa: PLC0415
                gc = shared_gigachat()
                self._ru = FailoverLLM([("gigachat", GatedLLM("gigachat", gc, Gate("gigachat",
                                                                                     max_parallel_for("gigachat"))))])
                if self.wrap_ru is not None:
                    self._ru = self.wrap_ru(self._ru)
            return self._ru
        return self.get_cloud()

    def model(self, name: str) -> str:
        try:
            if name == RU and self._ru is None:
                return os.getenv("GIGACHAT_MODEL") or "GigaChat-2-Max"
            return str(getattr(self.client(name), "model", "") or "")
        except Exception:  # noqa: BLE001  a status line never fails
            return ""

    def info(self) -> list[dict]:
        d = self.default()
        return [{"name": n, "label": LABELS[n], "hint": HINTS[n], "model": self.model(n), "default": n == d}
                for n in self.names()]

    def decide(self, requested: str | None) -> tuple[str, str | None]:
        """(contour, note). An unavailable or unknown request gives the default and says so."""
        req = (requested or "").strip().lower() or None
        if req is None:
            return self.default(), None
        if req in self.names():
            return req, None
        dflt = self.default()
        why = "недоступен на этом сервере" if req in NAMES else "неизвестен"
        return dflt, f"Контур «{req}» {why}, диалог идёт в контуре «{contour_label(dflt)}»."

    def bind(self, store: Any, dialog_id: str, requested: str | None = None) -> dict:
        """Fix the contour of the dialog (the first turn stores it, later turns read it) and select its client for the
        calls of this turn. Returns {contour, note, model}."""
        row = stored(store, dialog_id)
        if row is None:
            name, note = self.decide(requested if requested is not None else REQ.get())
            with store.lock:
                store.db.execute("INSERT OR IGNORE INTO dialog_contour(dialog_id, contour, requested, note, created) "
                                 "VALUES (?,?,?,?,?)", (dialog_id, name, requested or REQ.get(), note, time.time()))
                store.db.commit()
            row = {"contour": name, "note": note}
        name = row["contour"] if row["contour"] in NAMES else CLOUD
        CUR.set(self.client(name))
        return {"contour": name, "note": row.get("note"), "model": self.model(name)}

    def client_for_dialog(self, store: Any, dialog_id: str) -> Any:
        """The client of a dialog for work outside the turn (the manager draft): its own contour, never the other."""
        row = stored(store, dialog_id)
        return self.client(row["contour"] if row and row["contour"] in NAMES else self.default())

    def dialog_info(self, store: Any, dialog_id: str | None) -> dict:
        row = stored(store, dialog_id) if dialog_id else None
        name = row["contour"] if row and row["contour"] in NAMES else self.default()
        return {"contour": name, "contour_label": contour_label(name), "contour_model": self.model(name),
                "contour_note": (row or {}).get("note")}


def release() -> None:
    """The turn is over: the next call of this context starts with no selected client."""
    CUR.set(None)
