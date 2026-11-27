"""Customer requisites of the КП draft (company, ИНН, КПП) and the rebuild of the КП PDF with the «Заказчик» row.

152-ФЗ rule of the task owner: the requisites NEVER go to the model. They live only in the table `kp_customer`
of the dialog database. The agent loop does not read this table: it builds model messages from the dialog
messages, slots and steps (app/agent/loop.py), and the form posts here, not to /api/chat. A test checks that the
model requests of a later turn do not hold them (tests/test_kp_customer.py).
"""
from __future__ import annotations

import datetime as dt
import hashlib
import logging
import os
import re
import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from app.api.manager import require_token
from app.kp.requisites import customer_line, validate

log = logging.getLogger("podbor.kp_customer")
router = APIRouter()

# Same terms as the КП of the agent tool kp_draft (app/agent/tools.py _kp_draft).
PAYMENT_TERMS = "100% предоплата"
DELIVERY_TERM = "уточнит менеджер"
VALID_DAYS = 5
NO_ACCESS = "нет доступа к диалогу"

SCHEMA = """
CREATE TABLE IF NOT EXISTS kp_customer (
  dialog_id TEXT PRIMARY KEY, company TEXT NOT NULL, inn TEXT NOT NULL, kpp TEXT, updated REAL, author TEXT
);
CREATE TABLE IF NOT EXISTS kp_rebuilt (kp_id TEXT PRIMARY KEY, path TEXT NOT NULL, stamp TEXT NOT NULL, updated REAL);
"""


class CustomerIn(BaseModel):
    company: str | None = None
    inn: str | None = None
    kpp: str | None = None


# ---------- storage (own tables in the dialog database; the agent store is not changed) ----------
def _ensure(store: Any) -> None:
    if getattr(store, "_kp_customer_ready", False):
        return
    with store.lock:
        store.db.executescript(SCHEMA)
        store.db.commit()
    store._kp_customer_ready = True


def _rows(store: Any, sql: str, params: tuple = ()) -> list[dict]:
    _ensure(store)
    with store.lock:
        return [dict(r) for r in store.db.execute(sql, params).fetchall()]


def _write(store: Any, sql: str, params: tuple) -> None:
    _ensure(store)
    with store.lock:
        store.db.execute(sql, params)
        store.db.commit()


def get_customer(store: Any, dialog_id: str) -> dict | None:
    rows = _rows(store, "SELECT company, inn, kpp, updated, author FROM kp_customer WHERE dialog_id=?", (dialog_id,))
    return rows[0] if rows else None


def set_customer(store: Any, dialog_id: str, req: dict, author: str) -> None:
    _write(store, "INSERT INTO kp_customer(dialog_id, company, inn, kpp, updated, author) VALUES (?,?,?,?,?,?) "
                  "ON CONFLICT(dialog_id) DO UPDATE SET company=excluded.company, inn=excluded.inn, kpp=excluded.kpp, "
                  "updated=excluded.updated, author=excluded.author",
           (dialog_id, req["company"], req["inn"], req.get("kpp"), time.time(), author))


def public_customer(c: dict | None) -> dict | None:
    if not c:
        return None
    req = {"company": c["company"], "inn": c["inn"], "kpp": c.get("kpp")}
    return {**req, "line": customer_line(req), "author": c.get("author")}


def last_kp(store: Any, dialog_id: str) -> dict | None:
    rows = [k for k in store.kps() if k["dialog_id"] == dialog_id]
    return max(rows, key=lambda k: k["ts"]) if rows else None


def _stamp(req: dict) -> str:
    return hashlib.sha256(f"{req['company']}|{req['inn']}|{req.get('kpp') or ''}".encode()).hexdigest()[:16]


# ---------- rebuild ----------
def _build(agent: Any, kp: dict, req: dict | None, approved: bool) -> str:
    """The КП PDF again from its stored rows (numbers were checked by code at kp_draft)."""
    d = agent.store.get(kp["dialog_id"]) or {}
    coupon = (d.get("slots") or {}).get("coupon")
    issued = dt.date.fromtimestamp(kp["ts"] or time.time())
    args = (kp["items"], None, PAYMENT_TERMS, DELIVERY_TERM, issued + dt.timedelta(days=VALID_DAYS))
    kw: dict = {}
    if req:
        kw["customer"] = req
    if approved:
        kw["approved"] = True
    if coupon:
        from app.agent.policy import COUPON_PERCENT  # noqa: PLC0415  (read only)
        kw["discount"] = {"percent": COUPON_PERCENT, "code": coupon}
    return str(agent.kp_builder(*args, **kw))


def _stamp_of(req: dict, approved: bool) -> str:
    return _stamp(req) + ("+a" if approved else "")


def rebuild(agent: Any, kp_id: str, req: dict) -> str:
    """Write the КП again with the customer row (and the approved marks when the manager approved it)."""
    st = agent.store
    kp = st.get_kp(kp_id)
    if kp is None:
        raise KeyError(kp_id)
    approved = kp.get("status") == "approved"
    path = _build(agent, kp, req, approved)
    _write(st, "INSERT INTO kp_rebuilt(kp_id, path, stamp, updated) VALUES (?,?,?,?) ON CONFLICT(kp_id) DO UPDATE "
               "SET path=excluded.path, stamp=excluded.stamp, updated=excluded.updated",
           (kp_id, path, _stamp_of(req, approved), time.time()))
    return path


def rebuild_approved(agent: Any, kp_id: str) -> str:
    """After the manager approves: the same КП id, a new PDF with no draft line and «Подпись и печать ставит
    менеджер» (app/kp/kp.py approved=True). With requisites the «Заказчик» version is rebuilt too. Returns the path
    that GET /kp/{id}.pdf serves now."""
    st = agent.store
    kp = st.get_kp(kp_id)
    if kp is None:
        raise KeyError(kp_id)
    c = get_customer(st, kp["dialog_id"])
    if c:
        return rebuild(agent, kp_id, {"company": c["company"], "inn": c["inn"], "kpp": c.get("kpp")})
    path = _build(agent, kp, None, True)
    with st.lock:  # the plain version of an approved КП replaces the draft file of the same id
        st.db.execute("UPDATE kps SET path=? WHERE id=?", (path, kp_id))
        st.db.commit()
    return path


def version(agent: Any, kp: dict) -> int:
    """The ?v= of a КП link: the modification time of the file that is served now (a rebuild changes it)."""
    try:
        return int(os.path.getmtime(kp_path(agent, kp)))
    except OSError:
        return 0


def kp_path(agent: Any, kp: dict) -> str:
    """The file to serve for a КП: the version with the dialog's requisites; built on demand when the requisites
    came after this КП (a later КП of the same dialog). Falls back to the original draft on any error."""
    c = get_customer(agent.store, kp["dialog_id"])
    if not c:
        return kp["path"]
    rows = _rows(agent.store, "SELECT path, stamp FROM kp_rebuilt WHERE kp_id=?", (kp["id"],))
    want = _stamp_of(c, kp.get("status") == "approved")
    if rows and rows[0]["stamp"] == want and os.path.exists(rows[0]["path"]):
        return rows[0]["path"]
    try:
        return rebuild(agent, kp["id"], c)
    except Exception as e:  # the draft without requisites is still a valid draft for the manager
        log.warning("kp rebuild %s: %s", kp["id"], e)
        return kp["path"]


# ---------- requisites typed in the chat (read from the RAW message by code; the model gets only the masked text)
CHAT_INN_RE = re.compile(r"(?<!\d)(\d{12}|\d{10})(?!\d)")
CHAT_KPP_RE = re.compile(r"кпп\s*[:№-]?\s*(\d{4}[0-9A-Z]{2}\d{3})(?![0-9A-Z])", re.IGNORECASE)
CHAT_KPP_BARE_RE = re.compile(r"(?<![\dA-Z])(\d{9})(?!\d)")
CHAT_COMPANY_RE = re.compile(r"(?<![\wА-Яа-яЁё])((?:ООО|ОАО|ЗАО|ПАО|АО|НКО|АНО|ФГБУ|ГБУ|МБУ|МБОУ|ГУП|МУП)\s*"
                             r"(?:«[^»\n]{1,80}»|\"[^\"\n]{1,80}\"|[А-ЯЁA-Z][\wЁё-]*(?:\s+[А-ЯЁA-Z][\wЁё-]*){0,3})"
                             r"|ИП\s+[А-ЯЁ][а-яё-]+(?:\s+[А-ЯЁ]\.\s*[А-ЯЁ]\.?)?)")


def extract_requisites(raw: str) -> tuple[dict | None, dict[str, str]]:
    """(requisites, {}) when the message holds a valid ИНН (checksum) with a company and a КПП (none for an ИП);
    (None, errors) when it holds an ИНН-like number that does not pass; (None, {}) when it holds none."""
    t = raw or ""
    inns = [m.group(1) for m in CHAT_INN_RE.finditer(t)]
    if not inns or not re.search(r"инн|кпп|реквизит|ооо|ао\b|ип\b", t, re.IGNORECASE):
        return None, {}
    km = CHAT_KPP_RE.search(t)
    kpp = km.group(1) if km else None
    if kpp is None:
        bare = [m.group(1) for m in CHAT_KPP_BARE_RE.finditer(t)]
        kpp = bare[0] if len(bare) == 1 else None
    cm = CHAT_COMPANY_RE.search(t)
    company = cm.group(1).strip() if cm else None
    inn = next((x for x in inns if inn_error_ok(x)), inns[0])
    return validate(company, inn, kpp)


def inn_error_ok(inn: str) -> bool:
    from app.kp.requisites import inn_error  # noqa: PLC0415
    return inn_error(inn) is None


def save_customer(agent: Any, dialog_id: str, req: dict, author: str, need_kp: bool = True) -> dict | None:
    """Store the requisites of the dialog and rebuild its newest КП with the «Заказчик» row. The form endpoint and
    the chat use this one function. Returns the КП row, or None when the dialog has no КП yet (need_kp=False: the
    requisites are kept and the КП gets them when it is built; need_kp=True: LookupError)."""
    kp = last_kp(agent.store, dialog_id)
    if kp is None and need_kp:
        raise LookupError("no kp")
    set_customer(agent.store, dialog_id, req, author)
    if kp is not None:
        rebuild(agent, kp["id"], req)
    return kp


def _apply(request: Request, dialog_id: str, body: CustomerIn, author: str) -> dict:
    agent = request.app.state.get_agent()
    req, errs = validate(body.company, body.inn, body.kpp)
    if errs:
        raise HTTPException(422, {"message": "проверьте реквизиты", "errors": errs})
    try:
        kp = save_customer(agent, dialog_id, req, author)
    except LookupError:
        raise HTTPException(409, "в диалоге ещё нет черновика КП")
    except Exception as e:
        log.error("kp rebuild %s: %s", dialog_id, e)
        raise HTTPException(500, "реквизиты сохранены, но КП не пересобран: менеджер добавит их сам")
    return {"ok": True, "customer": req, "customer_line": customer_line(req), "kp_id": kp["id"],
            "kp_url": f"{agent.store.kp_url(kp['id'])}&v={int(time.time())}"}


@router.post("/api/dialogs/{dialog_id}/kp/customer")
def client_customer(dialog_id: str, body: CustomerIn, request: Request):
    """The client form «Реквизиты для КП». Needs the dialog key (header X-Dialog-Key or ?key=), always: the
    requisites are client data. An unknown id gives 403 too, so ids cannot be probed."""
    from app.api.main import is_manager, sent_key  # noqa: PLC0415
    st = request.app.state.get_agent().store
    if not is_manager(request) and not st.check_key(dialog_id, sent_key(request)):
        raise HTTPException(403, NO_ACCESS)
    if st.get(dialog_id) is None:
        raise HTTPException(404, "нет диалога")
    return _apply(request, dialog_id, body, "клиент")


@router.post("/api/manager/dialogs/{dialog_id}/kp/customer", dependencies=[Depends(require_token)])
def manager_customer(dialog_id: str, body: CustomerIn, request: Request):
    if request.app.state.get_agent().store.get(dialog_id) is None:
        raise HTTPException(404, "нет диалога")
    name = (request.headers.get("x-manager-name") or "менеджер").strip()[:80]
    return _apply(request, dialog_id, body, name)
