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


@router.get("/queue", dependencies=[Depends(require_token)])
def queue(request: Request):
    st = _agent(request).store
    dialogs = [d for d in st.list_dialogs() if d["status"] == "handoff" or d["has_draft"]]
    return {"dialogs": dialogs, "kps": st.kps(status="draft")}


@router.get("/dialogs", dependencies=[Depends(require_token)])
def dialogs(request: Request, status: str | None = None):
    return {"dialogs": _agent(request).store.list_dialogs(status=status)}


@router.get("/dialogs/{dialog_id}", dependencies=[Depends(require_token)])
def dialog(request: Request, dialog_id: str):
    st = _agent(request).store
    d = st.get(dialog_id)
    if not d:
        raise HTTPException(404, "нет диалога")
    return {"dialog": d, "messages": st.messages(dialog_id), "steps": st.steps(dialog_id)}


@router.post("/dialogs/{dialog_id}/reply", dependencies=[Depends(require_token)])
def reply(request: Request, dialog_id: str, body: Reply):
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
    return {"ok": True}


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
    return {"items": items}


@router.get("/stats", dependencies=[Depends(require_token)])
def stats(request: Request):
    return _agent(request).store.stats()
