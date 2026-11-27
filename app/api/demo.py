"""Read-only demo of the manager screen: `/manager.html?demo=1` with no token.

The data comes ONLY from seeded demonstration dialogs (`python -m app.api.seed_demo`): made-up texts of the scripted
scenes, never a real client request, never a dialog of a real visitor. They live in their own database
(DEMO_DIALOGS_PATH, default var/demo_dialogs.sqlite), each marked in the table `demo_marks` (demo=1); an endpoint
returns a dialog only when it has the mark. They never enter the real queue or the real stats. Every write is
refused with 403.
"""
from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from app.api import review
from app.api.manager import fix_summary, in_queue, kb_question, state_stats, with_claims, with_questions

router = APIRouter(prefix="/api/manager/demo")
DEMO_OFF = "демо-режим: действия отключены"
MARKS_SQL = "CREATE TABLE IF NOT EXISTS demo_marks (dialog_id TEXT PRIMARY KEY, demo INTEGER DEFAULT 1, scene TEXT)"
_STORE: dict = {}


def demo_path() -> Path:
    return Path(os.getenv("DEMO_DIALOGS_PATH", "var/demo_dialogs.sqlite"))


def _autoseed(p: Path) -> None:
    """DEMO_AUTOSEED (default 1): seed when the file is missing or older than DEMO_RESEED_MIN (default 30), so the
    waiting timers of the demo stay a few minutes old."""
    if os.getenv("DEMO_AUTOSEED", "1") == "0":
        return
    stale = not p.exists()
    if not stale:
        try:
            import sqlite3  # noqa: PLC0415
            con = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
            try:
                row = con.execute("SELECT value FROM app_settings WHERE key='demo_seeded_at'").fetchone()
            finally:
                con.close()
            stale = not row or time.time() - float(row[0]) > float(os.getenv("DEMO_RESEED_MIN", "30")) * 60
        except Exception:  # noqa: BLE001  an old or broken file: seed again
            stale = True
    if stale:
        from app.api.seed_demo import seed  # noqa: PLC0415
        _STORE.clear()
        seed(p)


def store() -> Any | None:
    p = demo_path()
    _autoseed(p)
    if not p.exists():
        return None
    key = str(p.resolve())
    if key not in _STORE:
        from app.agent.memory import DialogStore  # noqa: PLC0415
        st = DialogStore(p)
        with st.lock:
            st.db.execute(MARKS_SQL)
            # the demo file holds demo dialogs only: anything with no mark is dropped before the first answer
            for t, col in (("messages", "dialog_id"), ("steps", "dialog_id"), ("dialogs", "id")):
                st.db.execute(f"DELETE FROM {t} WHERE {col} NOT IN (SELECT dialog_id FROM demo_marks WHERE demo=1)")
            st.db.commit()
        _STORE.clear()
        _STORE[key] = st
    return _STORE[key]


def marked(st: Any) -> set[str]:
    with st.lock:
        return {r[0] for r in st.db.execute("SELECT dialog_id FROM demo_marks WHERE demo=1").fetchall()}


def _rows(st: Any) -> list[dict]:
    ids = marked(st)
    return [d for d in st.list_dialogs(limit=1000) if d["id"] in ids]


def _need(dialog_id: str) -> Any:
    st = store()
    if st is None or dialog_id not in marked(st):
        raise HTTPException(404, "нет демо-диалога")
    return st


@router.get("/queue")
def queue():
    st = store()
    if st is None:
        return {"dialogs": [], "kps": [], "now": time.time(), "demo": True}
    rows = [d for d in with_claims(st, _rows(st)) if in_queue(d)]
    rows.sort(key=lambda d: d.get("wait_since") or d.get("handoff_at") or d.get("updated") or 0)
    return {"dialogs": with_questions(st, rows), "kps": [], "now": time.time(), "demo": True}


@router.get("/dialogs")
def dialogs(status: str | None = None, q: str | None = None):
    st = store()
    if st is None:
        return {"dialogs": [], "now": time.time(), "demo": True}
    rows = [d for d in _rows(st) if not status or d["status"] == status]
    if q and q.strip():
        from app.api.manager import search  # noqa: PLC0415
        rows = search(st, rows, q)
    return {"dialogs": with_questions(st, with_claims(st, rows)), "now": time.time(), "demo": True}


@router.get("/dialogs/{dialog_id}")
def dialog(dialog_id: str):
    st = _need(dialog_id)
    d = st.get(dialog_id)
    msgs = st.messages(dialog_id)
    with_claims(st, [d])
    d["handoff_summary"] = fix_summary(d.get("handoff_summary"), msgs)
    return {"dialog": d, "messages": msgs, "steps": st.steps(dialog_id),
            "kb_question": kb_question(d.get("handoff_summary"), msgs), "kp": _kp_of(st, dialog_id),
            "kp_customer": None, "demo": True}


def _kp_of(st: Any, dialog_id: str) -> dict | None:
    rows = [k for k in st.kps() if k["dialog_id"] == dialog_id]
    if not rows:
        return None
    k = max(rows, key=lambda r: r["ts"])
    return {"id": k["id"], "url": f"/api/manager/demo/kp/{k['id']}.pdf", "status": k["status"]}


@router.get("/kp/{name}")
def kp_file(name: str):
    """The КП PDF of a seeded demo dialog only (made-up dialog, real feed offers); any other id: 404."""
    from fastapi.responses import FileResponse  # noqa: PLC0415
    st = store()
    kp = st.get_kp(name.removesuffix(".pdf")) if st is not None else None
    if kp is None or kp["dialog_id"] not in marked(st) or not Path(kp["path"]).exists():
        raise HTTPException(404, "нет демо-КП")
    return FileResponse(kp["path"], media_type="application/pdf", filename="KP_demo.pdf",
                        headers={"Cache-Control": "no-cache"})


@router.get("/dialogs/{dialog_id}/copilot")
def copilot(dialog_id: str):
    st = _need(dialog_id)
    from app.api import copilot as cp  # noqa: PLC0415
    d = st.get(dialog_id)
    if d.get("status") != "handoff":
        return {"status": "none"}
    return {"status": "ready", "text": cp.template(cp.facts(st, dialog_id)), "source": "template",
            "label": cp.LABEL, "code": d.get("handoff_code")}


@router.get("/stats")
def stats():
    st = store()
    if st is None:
        return {"dialogs": 0, "demo": True}
    out = st.stats()
    from app.api.manager import cost_units  # noqa: PLC0415
    out.update(cost_units(st, out))
    out.update(state_stats(st, with_claims(st, _rows(st))))
    out["review"] = review.stats(st)
    out["review"]["mode"] = "selective"
    out["demo"] = True
    return out


@router.get("/review/queue")
def review_queue():
    st = store()
    if st is None:
        return {"items": [], "stats": {}, "now": time.time(), "demo": True}
    ids = marked(st)
    items = [x for x in review.queue_items(st) if x["dialog_id"] in ids]
    s = review.stats(st)
    s["mode"] = "selective"
    return {"items": items, "stats": s, "now": time.time(), "demo": True}


@router.get("/review/settings")
def review_settings():
    return {"mode": "selective", "modes": list(review.MODES), "sla_min": review.sla_min(),
            "auto_send_min": review.auto_send_min(), "demo": True}


@router.get("/problems")
def problems():
    st = store()
    if st is None:
        return {"items": [], "rules": {}, "demo": True}
    from app.api import mgr_tools  # noqa: PLC0415
    ids = marked(st)
    return {"items": [x for x in mgr_tools.problems(st) if x["dialog_id"] in ids], "rules": mgr_tools.RULES,
            "now": time.time(), "demo": True}


@router.get("/catalog/status")
def catalog_status():
    from app.api import catalog_ops  # noqa: PLC0415
    return {**catalog_ops.status(), "path": None, "demo": True}


@router.get("/replay")
def replay():
    """The replay summary (eval/replay_summary.json): numbers, record ids, codes and catalog names only, no text of
    a request (eval/replay.py checks it before the write), so the read-only demo may show it."""
    from app.api import analytics  # noqa: PLC0415
    p = analytics.summary_path()
    if not p.is_file():
        raise HTTPException(404, analytics.NO_REPLAY)
    import json  # noqa: PLC0415
    return {**json.loads(p.read_text(encoding="utf-8")), "demo": True}


@router.get("/unanswered")
def unanswered():
    return {"items": [], "demo": True}


@router.get("/kb")
def kb():
    st = store()
    if st is None:
        return {"items": [], "demo": True}
    ids = marked(st)
    return {"items": [e for e in st.kb_added() if e.get("dialog_id") in ids], "demo": True}


@router.get("/offer/{offer_id}")
def offer(request: Request, offer_id: str):
    """Public feed facts of one offer (name, article, price, band) for the static product block of the demo page,
    so the page never shows a price the stand catalog does not have."""
    cat = getattr(request.app.state.get_agent(), "catalog", None)
    get = getattr(cat, "get_offer", None)
    o = get(offer_id[:40]) if callable(get) else None
    if o is None:
        raise HTTPException(404, "нет такой позиции в каталоге")
    d = o if isinstance(o, dict) else o.model_dump()
    price = d.get("price")
    return {"id": str(d.get("id") or d.get("offer_id") or offer_id), "name": d.get("name"), "article": d.get("article"),
            "url": d.get("url"), "price": float(price) if price not in (None, "") else None,
            "band_from": d.get("band_from"), "band_to": d.get("band_to"), "band_unit": d.get("band_unit")}


@router.api_route("/{path:path}", methods=["POST", "PUT", "PATCH", "DELETE"])
def refuse(path: str):
    raise HTTPException(403, DEMO_OFF)
