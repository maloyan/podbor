"""Manager endpoints (header X-Manager-Token)."""
from __future__ import annotations

import hmac
import os

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel

router = APIRouter(prefix="/api/manager")


def require_token(x_manager_token: str | None = Header(default=None)) -> None:
    expected = os.getenv("MANAGER_TOKEN", "")
    if not expected:
        raise HTTPException(503, "MANAGER_TOKEN не задан")
    if not x_manager_token or not hmac.compare_digest(x_manager_token, expected):
        raise HTTPException(401, "неверный токен")


def _agent(request: Request):
    return request.app.state.get_agent()


class Reply(BaseModel):
    text: str | None = None
    send_draft: bool = False
    close: bool = False
    save_to_kb: bool = False      # learning loop: keep this answer as a knowledge base entry
    question: str | None = None   # the question form of the entry; default = the last client message
    author: str | None = None     # manager name for the entry; else header X-Manager-Name


def with_questions(st, rows: list[dict]) -> list[dict]:
    """Add `question` = the last client message (PII-masked) to each row: the list shows what the client asked,
    not a 32-hex id."""
    if not rows or not hasattr(st, "db"):
        return rows
    with st.lock:
        got = st.db.execute(
            "SELECT dialog_id, masked, content FROM messages WHERE id IN "
            "(SELECT MAX(id) FROM messages WHERE role='user' GROUP BY dialog_id)").fetchall()
    from app.agent.pii import mask_pii  # noqa: PLC0415
    last = {r[0]: r[1] or mask_pii(r[2] or "") for r in got}
    for r in rows:
        q = last.get(r.get("dialog_id") or r.get("id"))
        if q:
            r["question"] = q[:200]
    return rows


@router.get("/queue", dependencies=[Depends(require_token)])
def queue(request: Request):
    st = _agent(request).store
    dialogs = [d for d in st.list_dialogs() if d["status"] == "handoff" or d["has_draft"]]
    return {"dialogs": with_questions(st, dialogs), "kps": with_questions(st, st.kps(status="draft"))}


@router.get("/dialogs", dependencies=[Depends(require_token)])
def dialogs(request: Request, status: str | None = None):
    st = _agent(request).store
    return {"dialogs": with_questions(st, st.list_dialogs(status=status))}


@router.get("/dialogs/{dialog_id}", dependencies=[Depends(require_token)])
def dialog(request: Request, dialog_id: str):
    st = _agent(request).store
    d = st.get(dialog_id)
    if not d:
        raise HTTPException(404, "нет диалога")
    from app.api import kp_customer  # noqa: PLC0415  (imports this module)
    kp = kp_customer.last_kp(st, dialog_id)
    return {"dialog": d, "messages": st.messages(dialog_id), "steps": st.steps(dialog_id),
            "kp": {"id": kp["id"], "url": f"/kp/{kp['id']}.pdf", "status": kp["status"]} if kp else None,
            "kp_customer": kp_customer.public_customer(kp_customer.get_customer(st, dialog_id))}


@router.post("/dialogs/{dialog_id}/reply", dependencies=[Depends(require_token)])
def reply(request: Request, dialog_id: str, body: Reply, x_manager_name: str | None = Header(default=None)):
    st = _agent(request).store
    d = st.get(dialog_id)
    if not d:
        raise HTTPException(404, "нет диалога")
    if body.send_draft or (not body.text and d["draft"]):
        draft = d["draft"]
        if not draft:
            raise HTTPException(409, "нет черновика")
        text = body.text or draft["text"]
        rendered = {k: v for k, v in draft.items() if k != "meta"}
        rendered["text"] = text
        st.add_message(dialog_id, "assistant", text, meta={**draft.get("meta", {}), "rendered": rendered,
                                                           "approved_by_manager": True})
        st.set_draft(dialog_id, None)
    elif body.text:
        st.add_message(dialog_id, "manager", body.text)
    else:
        raise HTTPException(422, "нужен text или send_draft")
    st.mark_manager_replied(dialog_id)
    st.set_status(dialog_id, "closed" if body.close else "open")
    out: dict = {"ok": True}
    if body.save_to_kb:
        answer = body.text or (d["draft"] or {}).get("text")
        question = (body.question or "").strip() or next(
            (m["masked"] or m["content"] for m in reversed(st.messages(dialog_id)) if m["role"] == "user"), "")
        if not answer or not question:
            raise HTTPException(422, "для базы знаний нужны вопрос и ответ")
        out["kb_id"] = st.kb_add(question, answer, (body.author or x_manager_name or "менеджер").strip()[:80], dialog_id)
    return out


@router.get("/kb", dependencies=[Depends(require_token)])
def kb_added(request: Request):
    """Knowledge base entries added by managers (source: manager, author, date)."""
    return {"items": _agent(request).store.kb_added()}


@router.post("/kp/{kp_id}/approve", dependencies=[Depends(require_token)])
def approve_kp(request: Request, kp_id: str):
    st = _agent(request).store
    if not st.get_kp(kp_id):
        raise HTTPException(404, "нет КП")
    st.approve_kp(kp_id)
    return {"id": kp_id, "status": "approved"}


@router.get("/unanswered", dependencies=[Depends(require_token)])
def unanswered(request: Request):
    agent = _agent(request)
    items = agent.store.unanswered()
    kb_items = getattr(agent.kb, "unanswered", None)
    if callable(kb_items):
        try:
            items += list(kb_items())
        except Exception:  # optional method of module D
            pass
    # the kb module and the store share one table when they share the database: drop the doubles
    seen, out = set(), []
    for it in items:
        key = (it.get("dialog_id"), it.get("question"))
        if key not in seen:
            seen.add(key)
            out.append(it)
    return {"items": out}


NOTIFY_TEST_TEXT = "Проверка уведомлений стенда Подбор"


@router.post("/notify-test", dependencies=[Depends(require_token)])
async def notify_test(request: Request):
    """Self-test of the Telegram notice: one fixed text to the manager chat. {"sent": bool, "reason": str}."""
    notifier = getattr(_agent(request), "notifier", None)
    if notifier is None or not getattr(notifier, "enabled", False):
        return {"sent": False, "reason": "not configured: TELEGRAM_BOT_TOKEN / TELEGRAM_MANAGER_CHAT_ID not set"}
    sent, reason = await notifier.send_text(NOTIFY_TEST_TEXT)
    return {"sent": sent, "reason": reason}


@router.get("/stats", dependencies=[Depends(require_token)])
def stats(request: Request):
    return _agent(request).store.stats()
