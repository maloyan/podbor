"""Mode «Ответ проверяет менеджер» (review mode): the first stage of a pilot, the shadow mode.

Values (stored in the dialog database, switched on the manager screen; default from env REVIEW_MODE):
- off: the agent answers the client at once (the stand default; speed is the owner's main pain);
- selective (env alias «handoffs»): an answer waits as a draft when it carries a card with a price, a КП, a coupon
  or has low confidence; knowledge base answers and clarifying questions go at once;
- all: every agent answer waits.
A hand-off answer, the operator confirmation and a complaint answer never wait: the dialog is with the manager
already and the text holds no fact.

A waiting answer: the turn runs fully (the steps stream as usual; the text stream and the early cards are held back),
the stored agent message becomes the dialog draft (`dialogs.draft` with a `review` key), the client gets the pending
answer «Ответ готов и проверяется менеджером. Обычно это до N минут.» (N = REVIEW_SLA_MIN, default 2). The widget
poll gets the approved answer later. A new client message replaces a waiting draft (outcome «superseded»).
REVIEW_AUTO_SEND_MIN (default 0 = never): a draft older than N minutes goes to the client with the mark
«отправлено без проверки по таймауту» and is flagged for the manager.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import statistics
import time
from decimal import Decimal, InvalidOperation
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel

from app.api import opsdb
from app.api.manager import MIN_KB_QUESTION, _release, kb_question, require_token

log = logging.getLogger("podbor.review")
router = APIRouter(prefix="/api/manager/review")

MODES = ("off", "selective", "all")
ALIASES = {"off": "off", "0": "off", "": "off", "selective": "selective", "handoffs": "selective",
           "all": "all", "on": "all", "1": "all"}
PENDING_TEXT = "Ответ готов и проверяется менеджером. Обычно это до {n} мин."
NUMBER_REFUSED = ("Цены и суммы здесь не правятся вручную: число «{num}» не совпадает с карточками черновика. "
                  "Уберите его или нажмите «Не отправлять» и ответьте клиенту сами.")
REJECT_REASON = "черновик агента отклонён: менеджер отвечает сам"
REASON_RU = {"price": "карточка с ценой", "kp": "черновик КП", "coupon": "купон", "low": "низкая уверенность",
             "all": "режим «все ответы»"}
NEVER_HOLD_PATHS = ("fast_operator", "fast_complaint")


def sla_min() -> int:
    try:
        return max(1, int(os.getenv("REVIEW_SLA_MIN", "2")))
    except ValueError:
        return 2


def auto_send_min() -> float:
    try:
        return max(0.0, float(os.getenv("REVIEW_AUTO_SEND_MIN", "0")))
    except ValueError:
        return 0.0


def get_mode(st: Any) -> str:
    stored = opsdb.get_setting(st, "review_mode")
    if stored in MODES:
        return stored
    return ALIASES.get(os.getenv("REVIEW_MODE", "off").strip().lower(), "off")


def pending_text() -> str:
    return PENDING_TEXT.format(n=sla_min())


def _priced(c: Any) -> bool:
    if not isinstance(c, dict):
        return False
    for k in ("price", "total", "unit_price"):
        v = c.get(k)
        try:
            if v not in (None, "") and Decimal(str(v)) > 0:
                return True
        except (InvalidOperation, ValueError):
            continue
    return False


def hold_reason(mode: str, ans: dict, path: str | None = None) -> str | None:
    """Why this answer waits for the manager, or None when it goes to the client at once."""
    if mode == "off" or not isinstance(ans, dict) or ans.get("pending") or ans.get("handoff"):
        return None
    if path in NEVER_HOLD_PATHS:
        return None
    if mode == "all":
        return "all"
    if ans.get("kp_url"):
        return "kp"
    if any(_priced(c) for c in ans.get("cards") or []):
        return "price"
    if ans.get("coupon"):
        return "coupon"
    if ans.get("confidence") == "low":
        return "low"
    return None


def pending_answer(ans: dict) -> dict:
    return {"text": pending_text(), "cards": [], "quick_replies": [], "sources": [], "handoff": False,
            "kp_url": None, "pending": True, "review": {"sla_min": sla_min()}, "notice": ans.get("notice"),
            "confidence": None}


def supersede(st: Any, dialog_id: str) -> bool:
    """A new client message while a draft waits: the draft is dropped (outcome «superseded»)."""
    d = st.get(dialog_id)
    if not d or not (d.get("draft") or {}).get("review"):
        return False
    st.set_draft(dialog_id, None)
    opsdb.execute(st, "UPDATE review_log SET outcome='superseded', decided=? WHERE dialog_id=? AND outcome='pending'",
                  (time.time(), dialog_id))
    return True


def hold(st: Any, dialog_id: str, ans: dict, reason: str) -> dict | None:
    """Move the agent message just stored by the turn into the dialog draft. Returns the draft or None when the
    stored message is not this answer (then the answer goes out as is)."""
    row = opsdb.last_assistant(st, dialog_id)
    if row is None or (row["content"] or "") != (ans.get("text") or ""):
        return None
    meta = dict(row["meta"])
    rendered = meta.pop("rendered", None) or dict(ans)
    opsdb.execute(st, "DELETE FROM messages WHERE id=?", (row["id"],))
    supersede(st, dialog_id)
    now = time.time()
    rid = opsdb.execute(st, "INSERT INTO review_log(dialog_id, created, outcome, reason) VALUES (?,?,?,?)",
                        (dialog_id, now, "pending", reason))
    draft = {**rendered, "meta": meta, "review": {"id": rid, "created": now, "reason": reason}}
    st.set_draft(dialog_id, draft)
    return draft


# ---------------------------------------------------------------- the number guard of «Править и отправить»
NUM_RE = re.compile(r"\d{1,3}(?:[   ]\d{3})+(?:[.,]\d{1,2})?|\d+(?:[.,]\d+)?")
MONEY_AFTER_RE = re.compile(r"^\s*(?:₽|руб|р\.|rub|\$|€|usd|eur)", re.IGNORECASE)


def _num(raw: str) -> Decimal | None:
    try:
        return Decimal(re.sub(r"[   ]", "", raw).replace(",", "."))
    except InvalidOperation:
        return None


def numbers(text: str) -> list[tuple[str, Decimal, bool]]:
    """(raw, value, money-like) for each number of the text."""
    out = []
    for m in NUM_RE.finditer(text or ""):
        v = _num(m.group())
        if v is not None:
            out.append((m.group(), v, bool(MONEY_AFTER_RE.match(text[m.end():m.end() + 5]))))
    return out


def _collect(x: Any, acc: set) -> None:
    if isinstance(x, dict):
        for v in x.values():
            _collect(v, acc)
    elif isinstance(x, (list, tuple)):
        for v in x:
            _collect(v, acc)
    elif isinstance(x, bool):
        return
    elif isinstance(x, (int, float, Decimal)):
        try:
            acc.add(Decimal(str(x)).normalize())
        except InvalidOperation:
            pass
    elif isinstance(x, str):
        for _, v, _m in numbers(x):
            acc.add(v.normalize())


def allowed_numbers(draft: dict) -> set:
    acc: set = set()
    _collect({k: draft.get(k) for k in ("text", "cards", "coupon")}, acc)
    return acc


def foreign_number(text: str, draft: dict) -> str | None:
    """The first money-like number of the edited text that the draft text and its cards do not hold.
    Money-like = written with a currency, or 1000 and more (a year 1990..2100 with no currency is fine)."""
    ok = allowed_numbers(draft)
    for raw, v, money in numbers(text):
        if v.normalize() in ok:
            continue
        is_year = v == v.to_integral_value() and 1990 <= v <= 2100
        if money or (v >= 1000 and not is_year):
            return raw.strip()
    return None


def _norm(t: str | None) -> str:
    return " ".join((t or "").split())


# ---------------------------------------------------------------- deliver / decide
def deliver(st: Any, dialog_id: str, draft: dict, text: str, outcome: str, author: str | None) -> None:
    """The approved (or auto-sent) draft becomes the agent message the widget poll shows."""
    now = time.time()
    rendered = {k: v for k, v in draft.items() if k not in ("meta", "review")}
    rendered["text"] = text
    rendered["reviewed"] = {"outcome": outcome, "by": author, "at": now}
    meta = {**(draft.get("meta") or {}), "rendered": rendered, "approved_by_manager": outcome != "auto",
            "review": {"outcome": outcome, "by": author, "at": now}}
    st.add_message(dialog_id, "assistant", text, meta=meta)
    st.set_draft(dialog_id, None)
    rid = (draft.get("review") or {}).get("id")
    opsdb.execute(st, "UPDATE review_log SET outcome=?, decided=?, author=?, flagged=? WHERE id=?",
                  (outcome, now, author, 1 if outcome == "auto" else 0, rid))


def auto_send_due(st: Any, now: float | None = None) -> int:
    """REVIEW_AUTO_SEND_MIN > 0: send every draft older than that with the mark «по таймауту». Returns the count."""
    limit = auto_send_min()
    if limit <= 0:
        return 0
    now = now or time.time()
    due = opsdb.rows(st, "SELECT id, dialog_id FROM review_log WHERE outcome='pending' AND created<=?",
                     (now - limit * 60,))
    n = 0
    for r in due:
        d = st.get(r["dialog_id"])
        draft = (d or {}).get("draft") or {}
        if (draft.get("review") or {}).get("id") != r["id"]:
            opsdb.execute(st, "UPDATE review_log SET outcome='superseded', decided=? WHERE id=?", (now, r["id"]))
            continue
        deliver(st, r["dialog_id"], draft, draft.get("text") or "", "auto", None)
        n += 1
    return n


def _waiting(st: Any, dialog_id: str) -> dict:
    d = st.get(dialog_id)
    if not d:
        raise HTTPException(404, "нет диалога")
    draft = d.get("draft") or {}
    if not draft.get("review"):
        raise HTTPException(409, "нет черновика на проверке")
    return d


def stats(st: Any) -> dict:
    got = opsdb.rows(st, "SELECT outcome, created, decided, flagged FROM review_log")
    count = {k: sum(1 for r in got if r["outcome"] == k) for k in ("sent", "edited", "rejected", "auto", "pending",
                                                                    "superseded")}
    decided = count["sent"] + count["edited"] + count["rejected"] + count["auto"]
    waits = [r["decided"] - r["created"] for r in got
             if r["outcome"] in ("sent", "edited", "rejected") and r["decided"] and r["created"]]
    share = (lambda k: round(count[k] / decided, 3) if decided else 0.0)
    return {"mode": get_mode(st), "sla_min": sla_min(), "auto_send_min": auto_send_min(),
            **count, "decided": decided,
            "share_sent": share("sent"), "share_edited": share("edited"), "share_rejected": share("rejected"),
            "share_auto": share("auto"),
            "median_wait_s": round(statistics.median(waits), 1) if waits else None,
            "flagged": sum(1 for r in got if r["flagged"])}


def queue_items(st: Any, now: float | None = None) -> list[dict]:
    """Drafts on review, the oldest first: question, draft, cards, steps of that turn, sources, confidence, wait."""
    from app.agent.pii import mask_pii  # noqa: PLC0415
    now = now or time.time()
    out = []
    for d in st.list_dialogs(limit=1000):
        if not d.get("has_draft"):
            continue
        full = st.get(d["id"]) or {}
        draft = full.get("draft") or {}
        rv = draft.get("review")
        if not rv:
            continue
        msgs = st.messages(d["id"])
        users = [m for m in msgs if m["role"] == "user"]
        q = (users[-1].get("masked") or mask_pii(users[-1].get("content") or "")) if users else ""
        turn = len(users)
        steps = [s for s in st.steps(d["id"]) if s.get("turn") == turn and s.get("tool") != "start"]
        created = float(rv.get("created") or d.get("updated") or now)
        wait = max(0.0, now - created)
        out.append({"dialog_id": d["id"], "created": created, "wait_s": round(wait, 1),
                    "late": wait >= sla_min() * 60, "warn": wait >= sla_min() * 30,
                    "question": q[:500], "text": draft.get("text") or "", "cards": draft.get("cards") or [],
                    "sources": draft.get("sources") or [], "kp_url": draft.get("kp_url"),
                    "coupon": draft.get("coupon"), "confidence": draft.get("confidence"),
                    "reason": rv.get("reason"), "reason_ru": REASON_RU.get(rv.get("reason") or "", ""),
                    "steps": steps, "status": d.get("status"),
                    "kb_question": kb_question(full.get("handoff_summary"), msgs)})
    out.sort(key=lambda x: x["created"])
    return out


# ---------------------------------------------------------------- Telegram notice for a draft
def notify_draft(agent: Any, dialog_id: str, question: str, text: str) -> None:
    notifier = getattr(agent, "notifier", None)
    if notifier is None or not getattr(notifier, "enabled", False):
        return
    from app.agent.notify import dialog_link  # noqa: PLC0415
    from app.agent.pii import mask_pii  # noqa: PLC0415
    msg = (f"Черновик ответа ждёт проверки (до {sla_min()} мин)\nВопрос: «{mask_pii(question or '')[:300]}»\n"
           f"Черновик: {mask_pii(text or '')[:700]}\n{dialog_link(dialog_id, getattr(notifier, 'base_url', None))}")
    try:
        task = asyncio.get_running_loop().create_task(notifier.send_text(msg))
        tasks = getattr(notifier, "_tasks", None)
        if isinstance(tasks, set):
            tasks.add(task)
            task.add_done_callback(tasks.discard)
    except RuntimeError:  # no running loop: the manager queue still has the draft
        pass


# ---------------------------------------------------------------- endpoints
def _store(request: Request):
    return request.app.state.get_agent().store


class ModeIn(BaseModel):
    mode: str


class SendIn(BaseModel):
    text: str | None = None
    save_to_kb: bool = False
    question: str | None = None
    author: str | None = None


class RejectIn(BaseModel):
    text: str | None = None
    author: str | None = None


@router.get("/settings", dependencies=[Depends(require_token)])
def get_settings(request: Request):
    st = _store(request)
    return {"mode": get_mode(st), "modes": list(MODES), "sla_min": sla_min(), "auto_send_min": auto_send_min()}


@router.post("/settings", dependencies=[Depends(require_token)])
def put_settings(request: Request, body: ModeIn, x_manager_name: str | None = Header(default=None)):
    mode = ALIASES.get((body.mode or "").strip().lower())
    if mode not in MODES:
        raise HTTPException(422, "режим: off, selective или all")
    st = _store(request)
    opsdb.set_setting(st, "review_mode", mode, (x_manager_name or "")[:80] or None)
    return {"mode": mode}


@router.get("/queue", dependencies=[Depends(require_token)])
def review_queue(request: Request):
    st = _store(request)
    auto_send_due(st)
    from app.api.archive_dialogs import visible  # noqa: PLC0415
    return {"items": visible(st, queue_items(st), "dialog_id"), "stats": stats(st), "now": time.time()}


@router.post("/{dialog_id}/send", dependencies=[Depends(require_token)])
def send(request: Request, dialog_id: str, body: SendIn, x_manager_name: str | None = Header(default=None)):
    """«Отправить» (no text or the same text) and «Править и отправить» (a new text; the cards stay as rendered by
    the server; a money number that no card holds is refused)."""
    st = _store(request)
    d = _waiting(st, dialog_id)
    draft = d["draft"]
    text = (body.text or "").strip() or draft.get("text") or ""
    edited = _norm(text) != _norm(draft.get("text"))
    if edited:
        bad = foreign_number(text, draft)
        if bad:
            raise HTTPException(422, NUMBER_REFUSED.format(num=bad))
    author = ((body.author or x_manager_name or "").strip()[:80]) or "менеджер"
    question = None
    if body.save_to_kb:
        question = " ".join((body.question or "").split()) or kb_question(d.get("handoff_summary"),
                                                                          st.messages(dialog_id))
        if len(question) < MIN_KB_QUESTION:
            raise HTTPException(422, f"вопрос для базы знаний: не короче {MIN_KB_QUESTION} знаков")
    deliver(st, dialog_id, draft, text, "edited" if edited else "sent", author)
    out: dict = {"ok": True, "outcome": "edited" if edited else "sent"}
    if body.save_to_kb and question:
        out["kb_id"] = st.kb_add(question, text, author, dialog_id)
    return out


@router.post("/{dialog_id}/reject", dependencies=[Depends(require_token)])
def reject(request: Request, dialog_id: str, body: RejectIn | None = None,
           x_manager_name: str | None = Header(default=None)):
    """«Не отправлять»: the draft never reaches the client. With a text, the manager's own reply goes out now;
    with no text, the dialog waits in the queue as a hand-off (client_request) taken by this manager."""
    st = _store(request)
    _waiting(st, dialog_id)
    body = body or RejectIn()
    author = ((body.author or x_manager_name or "").strip()[:80]) or "менеджер"
    now = time.time()
    st.set_draft(dialog_id, None)
    opsdb.execute(st, "UPDATE review_log SET outcome='rejected', decided=?, author=? WHERE dialog_id=? "
                      "AND outcome='pending'", (now, author, dialog_id))
    text = (body.text or "").strip()
    if text:
        st.add_message(dialog_id, "manager", text)
        st.mark_manager_replied(dialog_id)
        st.set_status(dialog_id, "open")
        _release(st, dialog_id)
        return {"ok": True, "outcome": "rejected", "sent": True}
    st.set_status(dialog_id, "handoff", reason=REJECT_REASON, code="client_request")
    from app.api.manager import _claims_ready  # noqa: PLC0415
    _claims_ready(st)
    with st.lock:
        st.db.execute("INSERT OR REPLACE INTO manager_claims(dialog_id, claimed_by, claimed_at) VALUES (?,?,?)",
                      (dialog_id, author, now))
        st.db.commit()
    return {"ok": True, "outcome": "rejected", "sent": False, "status": "handoff"}
