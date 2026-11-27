"""Manager endpoints (header X-Manager-Token)."""
from __future__ import annotations

import hmac
import logging
import os
import re
import time

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel

router = APIRouter(prefix="/api/manager")
log = logging.getLogger("podbor.manager")


WEAK_TOKENS = {"change-me", "changeme", "manager", "password", "secret"}
MIN_TOKEN_LEN = 8
MANAGER_OFF = "экран менеджера выключен: задайте MANAGER_TOKEN"


def manager_token() -> str | None:
    """The manager token, or None when it is empty, a known default or shorter than 8 characters (screen off)."""
    t = os.getenv("MANAGER_TOKEN", "").strip()
    if not t or t.lower() in WEAK_TOKENS or len(t) < MIN_TOKEN_LEN:
        return None
    return t


def token_ok(got: str | None) -> bool:
    """Constant-time compare with a valid manager token; False when the screen is off."""
    exp = manager_token()
    return bool(exp) and bool(got) and hmac.compare_digest(str(got).encode(), exp.encode())


def require_token(x_manager_token: str | None = Header(default=None)) -> None:
    if manager_token() is None:
        raise HTTPException(503, MANAGER_OFF)
    if not token_ok(x_manager_token):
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


# ---------------------------------------------------------------- wave 8: claims, waiting time, search, labels
# 6-8 managers work the queue at once: a manager takes a dialog («Взять в работу»), the others see who has it.
# The claim lives in its own table of the dialog database (created here, so app/agent/memory.py stays as it is).
CLAIMS_SQL = "CREATE TABLE IF NOT EXISTS manager_claims (dialog_id TEXT PRIMARY KEY, claimed_by TEXT, claimed_at REAL)"
# a hand-off for these codes has no checked model answer behind it: the label is «низкая», whatever the store says
LOW_CODES = ("model_unavailable", "checker_fallback")
NO_TASK = "задача не названа"
# words of a consent or a choice («да, подготовьте КП», «первый вариант»): not a question for the knowledge base
CONSENT_WORDS = set("""да ок окей хорошо давайте подготовьте подготовь подготовить оформите оформляйте оформить сделайте
сделать согласен согласна согласны нет спасибо первый второй третий первую вторую третью первый вариант варианты
вариант этот эту это подходит кп пожалуйста беру возьму берем берём его ее её на с и мне нам а тогда лучше отлично
супер годится устраивает нужно нужен надо счёт счет коммерческое предложение выставите выставить пришлите прислать
можно yes ok sure please""".split())
MIN_KB_QUESTION = 10


def _claims_ready(st) -> None:
    if getattr(st, "_claims_ready", False):
        return
    with st.lock:
        st.db.execute(CLAIMS_SQL)
        st.db.commit()
    st._claims_ready = True


def _claims(st) -> dict[str, dict]:
    _claims_ready(st)
    with st.lock:
        got = st.db.execute("SELECT dialog_id, claimed_by, claimed_at FROM manager_claims").fetchall()
    return {r[0]: {"claimed_by": r[1], "claimed_at": r[2]} for r in got}


def _release(st, dialog_id: str) -> None:
    _claims_ready(st)
    with st.lock:
        st.db.execute("DELETE FROM manager_claims WHERE dialog_id=?", (dialog_id,))
        st.db.commit()


def _is_handoff_msg(m: dict) -> bool:
    meta = m.get("meta") or {}
    return m.get("role") == "assistant" and bool(meta.get("handoff") or (meta.get("rendered") or {}).get("handoff"))


def handoff_at(messages: list[dict]) -> float | None:
    """Time of the hand-off the manager owes an answer to: the first hand-off message after the last manager reply."""
    start = None
    for m in messages:
        if m.get("role") == "manager" or (m.get("meta") or {}).get("approved_by_manager"):
            start = None
        elif start is None and _is_handoff_msg(m):
            start = m.get("ts")
    return start


def _masked(m: dict) -> str:
    from app.agent.pii import mask_pii  # noqa: PLC0415
    return m.get("masked") or mask_pii(m.get("content") or "")


def _is_consent(text: str) -> bool:
    words = re.findall(r"[a-zа-яё0-9]+", (text or "").lower())
    return not words or all(w in CONSENT_WORDS or w.isdigit() for w in words)


def kb_question(summary: str | None, messages: list[dict]) -> str:
    """The question a manager answer is stored under: the open question of the summary when it is a real question,
    else the last real client question (not «да», «подготовьте КП», «первый вариант»), else the first client text."""
    m = re.search(r"Открытый вопрос клиента: «(.+?)»\.?\s*$", summary or "", re.MULTILINE)
    if m and len(m.group(1).strip()) >= MIN_KB_QUESTION and not _is_consent(m.group(1)):
        return m.group(1).strip()
    users = [_masked(x).strip() for x in messages if x.get("role") == "user"]
    for t in reversed(users):
        if len(t) >= MIN_KB_QUESTION and not _is_consent(t):
            return t
    return users[0] if users else ""


OPEN_Q = "Открытый вопрос клиента"
OPEN_Q_RE = re.compile(r"^Открытый вопрос клиента:.*$", re.MULTILINE)
NO_OPEN_Q = "открытых вопросов нет"


def _answered(m: dict) -> bool:
    """A message that answers the client: a manager reply, a sent draft, or an agent answer that is not a hand-off."""
    return _is_manager_msg(m) or (m.get("role") == "assistant" and not _is_handoff_msg(m))


def fix_open_question(summary: str | None, messages: list[dict]) -> str | None:
    """«Открытый вопрос клиента» = the last client message (masked) when nobody answered it yet, else
    «открытых вопросов нет». The summary was written at the hand-off, so the line goes stale after an answer."""
    if not summary:
        return summary
    last_user = max((i for i, m in enumerate(messages) if m.get("role") == "user"), default=None)
    if last_user is None:
        return summary
    after = messages[last_user + 1:]
    # answered = a manager reply after the client, or the dialog ends on an agent answer (a hand-off is no answer:
    # «Позвать оператора» after an agent answer leaves the client waiting)
    if any(_is_manager_msg(m) for m in after) or (after and _answered(after[-1])):
        line = f"{OPEN_Q}: {NO_OPEN_Q}"
    else:
        text = " ".join(_masked(messages[last_user]).split())[:300]
        if not text:
            return summary
        line = f"{OPEN_Q}: «{text}»"
    if OPEN_Q_RE.search(summary):
        return OPEN_Q_RE.sub(lambda _m: line, summary, count=1)
    return summary if line.endswith(NO_OPEN_Q) else summary.rstrip("\n") + "\n" + line


def fix_summary(summary: str | None, messages: list[dict]) -> str | None:
    """«Клиенту нужно сейчас: задача не названа» when the client did write a request: show the first client message.
    The open question line follows the dialog (fix_open_question)."""
    summary = fix_open_question(summary, messages)
    if not summary or NO_TASK not in summary:
        return summary
    first = next((" ".join(_masked(x).split()) for x in messages if x.get("role") == "user"
                  and not _is_consent(_masked(x))), "")
    if not first:
        return summary
    if f"Открытый вопрос клиента: «{first[:300]}»" in summary:
        return summary.replace(NO_TASK, "см. открытый вопрос клиента", 1)
    return summary.replace(NO_TASK, "«" + first[:200] + "» (первое сообщение клиента)", 1)


# the stats group of a reason code (wave 11, item 11d): «нет в фиде» is a product the shop may sell but the price
# feed does not hold; the manager works it like «нет цены» (ask the vendor for the price)
CODE_GROUP = {"no_price": "price", "not_in_feed": "price", "not_in_catalog": "catalog", "special_terms": "terms",
              "tender": "terms", "documents": "terms", "client_request": "client", "low_confidence": "check",
              "checker_fallback": "check", "model_unavailable": "check"}


def code_label(code: str | None) -> str:
    from app.agent.policy import HANDOFF_LABELS  # noqa: PLC0415
    return HANDOFF_LABELS.get(code or "", HANDOFF_LABELS["low_confidence"]) if code else ""


def _low_conf(row: dict) -> dict:
    if row.get("handoff_code") in LOW_CODES and row.get("status") == "handoff":
        row["confidence"] = "low"
    if row.get("handoff_code"):
        row["handoff_label"] = code_label(row["handoff_code"])
        row["handoff_group"] = CODE_GROUP.get(row["handoff_code"], "check")
    return row


def with_claims(st, rows: list[dict]) -> list[dict]:
    """claimed_by / claimed_at, handoff_at (for the dialogs in the queue), the corrected confidence label and the
    manager-side state of the dialog (`mgr_state`, `mgr_state_ru`, `wait_since`, `claim_expired`)."""
    has_db = bool(rows) and hasattr(st, "db")
    claims = _claims(st) if has_db else {}
    closes = _closes(st) if has_db else {}
    ids = [r.get("dialog_id") or r.get("id") for r in rows]
    msgs = _light_messages(st, [i for i in ids if i]) if has_db else {}
    now = time.time()
    contours: dict[str, str] = {}
    if has_db:  # the model contour of each dialog (app/agent/llm_contour.py)
        try:
            from app.api import opsdb  # noqa: PLC0415
            contours = {x["dialog_id"]: x["contour"] for x in opsdb.rows(st, "SELECT dialog_id, contour FROM "
                                                                              "dialog_contour")}
        except Exception:  # noqa: BLE001  a store with no contour table (fakes)
            contours = {}
    for r, did in zip(rows, ids):
        c = claims.get(did) or {}
        r["claimed_by"], r["claimed_at"] = c.get("claimed_by"), c.get("claimed_at")
        if has_db and did:
            r["contour"] = contours.get(did)
        if r.get("status") == "handoff" and did:
            r["handoff_at"] = handoff_at(msgs.get(did) or st.messages(did)) or r.get("updated")
        if has_db and did:
            r.update(dialog_state(r, msgs.get(did) or [], c, closes.get(did), now))
        _low_conf(r)
    return rows


# ---------------------------------------------------------------- wave 11: dialog states, claim expiry, closing
# The state a manager sees, computed by code from the messages, the claim and the close record:
# waiting → in_work (claimed) → answered_by_manager (manager's reply is the last word) → client_replied (the client
# wrote after it: back up in the queue) → closed_by_manager («Закрыть диалог», optional outcome).
# closed_by_agent only when no hand-off happened.
CLOSES_SQL = ("CREATE TABLE IF NOT EXISTS manager_closes (dialog_id TEXT PRIMARY KEY, closed_by TEXT, closed_at REAL, "
              "outcome TEXT)")
CLOSE_OUTCOMES = {"sale": "продажа", "refusal": "отказ", "forwarded": "передано дальше"}
STATE_RU = {"waiting": "ждёт менеджера", "in_work": "в работе", "answered_by_manager": "отвечено менеджером",
            "client_replied": "клиент ответил", "closed_by_manager": "закрыт менеджером",
            "closed_by_agent": "закрыт агентом", "handoff_unanswered": "был передан, менеджер не ответил"}
QUEUE_STATES = ("waiting", "in_work", "client_replied")


def claim_ttl_s() -> float:
    """A claim with no manager action for this long (CLAIM_TTL_MIN, default 30 min) shows «бронь истекла»."""
    try:
        return max(1.0, float(os.getenv("CLAIM_TTL_MIN", "30"))) * 60
    except ValueError:
        return 1800.0


def _closes(st) -> dict[str, dict]:
    with st.lock:
        st.db.execute(CLOSES_SQL)
        got = st.db.execute("SELECT dialog_id, closed_by, closed_at, outcome FROM manager_closes").fetchall()
    return {r[0]: {"closed_by": r[1], "closed_at": r[2], "outcome": r[3]} for r in got}


def _light_messages(st, ids: list[str]) -> dict[str, list[dict]]:
    """role, ts and the hand-off / approval marks of the messages of these dialogs, in one query."""
    import json as _json  # noqa: PLC0415
    out: dict[str, list[dict]] = {}
    for i in range(0, len(ids), 500):
        part = ids[i:i + 500]
        with st.lock:
            got = st.db.execute(f"SELECT dialog_id, role, ts, meta FROM messages WHERE dialog_id IN "
                                f"({','.join('?' * len(part))}) ORDER BY id", part).fetchall()
        for did, role, ts, meta in got:
            try:
                mt = _json.loads(meta or "{}") or {}
            except ValueError:
                mt = {}
            rd = mt.get("rendered") or {}
            out.setdefault(did, []).append({"role": role, "ts": ts, "meta": {
                "handoff": mt.get("handoff"), "approved_by_manager": mt.get("approved_by_manager"),
                "rendered": {"handoff": rd.get("handoff")} if isinstance(rd, dict) else {}}})
    return out


def _is_manager_msg(m: dict) -> bool:
    return m.get("role") == "manager" or bool((m.get("meta") or {}).get("approved_by_manager"))


def claim_expired(claim: dict | None, msgs: list[dict], now: float | None = None) -> bool:
    """True when the claim is older than the TTL and no manager message came after it was taken."""
    if not claim or not claim.get("claimed_at"):
        return False
    last = float(claim["claimed_at"])
    for m in msgs:
        if _is_manager_msg(m) and (m.get("ts") or 0) > last:
            last = float(m["ts"])
    return (now or time.time()) - last > claim_ttl_s()


def dialog_state(row: dict, msgs: list[dict], claim: dict | None, close: dict | None, now: float | None = None) -> dict:
    users = [m for m in msgs if m.get("role") == "user"]
    out: dict = {"claim_expired": claim_expired(claim, msgs, now), "wait_since": None, "closed_by": None,
                 "close_outcome": None}
    late_user = close and any((m.get("ts") or 0) > (close.get("closed_at") or 0) for m in users)
    last_mgr = max((i for i, m in enumerate(msgs) if _is_manager_msg(m)), default=None)
    handed = row.get("status") == "handoff" or bool(row.get("handoff_code")) or any(_is_handoff_msg(m) for m in msgs)
    if close and not late_user:
        st_ = "closed_by_manager"
        out["closed_by"], out["close_outcome"] = close.get("closed_by"), close.get("outcome")
    elif row.get("status") == "handoff":
        st_ = "in_work" if claim and claim.get("claimed_by") and not out["claim_expired"] else "waiting"
        out["wait_since"] = handoff_at(msgs) or row.get("updated")
    elif last_mgr is not None or late_user:
        after = [m for m in msgs[(last_mgr if last_mgr is not None else -1) + 1:] if m.get("role") == "user"]
        if close:  # a client message after «Закрыть диалог» reopens it
            after = [m for m in after if (m.get("ts") or 0) > (close.get("closed_at") or 0)]
        st_ = "client_replied" if after else "answered_by_manager"
        if after:
            out["wait_since"] = after[0].get("ts")
    elif handed:
        st_ = "handoff_unanswered"
    else:
        st_ = "closed_by_agent"
    ru = STATE_RU[st_]
    if st_ == "in_work":
        ru = f"в работе у {claim.get('claimed_by')}"
    elif st_ == "closed_by_manager" and out["close_outcome"] in CLOSE_OUTCOMES:
        ru += f": {CLOSE_OUTCOMES[out['close_outcome']]}"
    out["mgr_state"], out["mgr_state_ru"] = st_, ru
    return out


def in_queue(row: dict) -> bool:
    """A dialog waits for a manager: a hand-off, a client reply after the manager's reply, or a draft to send."""
    return row.get("mgr_state") in QUEUE_STATES or row.get("status") == "handoff" or bool(row.get("has_draft"))


def state_counts(rows: list[dict]) -> dict[str, int]:
    out = {k: 0 for k in STATE_RU}
    for r in rows:
        if r.get("mgr_state") in out:
            out[r["mgr_state"]] += 1
    return out


def search(st, rows: list[dict], q: str) -> list[dict]:
    """Rows whose id, masked client text, agent text or shown product names hold `q` (case-insensitive)."""
    q = " ".join((q or "").split()).casefold()
    if not q:
        return rows
    import json as _json  # noqa: PLC0415
    with st.lock:
        got = st.db.execute("SELECT dialog_id, role, content, masked, meta FROM messages").fetchall()
    text: dict[str, list[str]] = {}
    for did, role, content, masked, meta in got:
        parts = text.setdefault(did, [])
        if role == "user":
            parts.append(_masked({"content": content, "masked": masked}))
        elif role in ("assistant", "manager"):
            parts.append(content or "")
            try:
                rd = (_json.loads(meta or "{}") or {}).get("rendered") or {}
            except ValueError:
                rd = {}
            parts += [str(c.get("name") or "") for c in rd.get("cards") or [] if isinstance(c, dict)]
    out = []
    for r in rows:
        did = r.get("dialog_id") or r.get("id") or ""
        hay = " ".join([did] + text.get(did, [])).casefold()
        if q in " ".join(hay.split()):
            out.append(r)
    return out


class Claim(BaseModel):
    name: str | None = None


def _name(body: Claim | None, header: str | None) -> str:
    n = " ".join(((body.name if body else None) or header or "").split())[:80]
    if not n:
        raise HTTPException(422, "нужно имя менеджера")
    return n


def with_questions(st, rows: list[dict]) -> list[dict]:
    """Add `question` = the last real client message (PII-masked; a consent such as «да, подготовьте КП» is skipped
    when the client wrote a real question before it) to each row: the list shows what the client asked."""
    if not rows or not hasattr(st, "db"):
        return rows
    with st.lock:
        got = st.db.execute("SELECT dialog_id, masked, content FROM messages WHERE role='user' ORDER BY id").fetchall()
    from app.agent.pii import mask_pii  # noqa: PLC0415
    last: dict[str, str] = {}
    for did, masked, content in got:
        t = masked or mask_pii(content or "")
        if did not in last or (len(t.strip()) >= MIN_KB_QUESTION and not _is_consent(t)):
            last[did] = t
    for r in rows:
        q = last.get(r.get("dialog_id") or r.get("id"))
        if q:
            r["question"] = q[:200]
    return rows


@router.get("/queue", dependencies=[Depends(require_token)])
def queue(request: Request):
    st = _agent(request).store
    from app.api.archive_dialogs import archived, visible  # noqa: PLC0415  (python -m app.api.archive_dialogs)
    dialogs = [d for d in with_claims(st, visible(st, st.list_dialogs())) if in_queue(d)]
    # the oldest waiting dialog first (a client reply after the manager waits since that message; a draft with no
    # hand-off waits since its last update)
    dialogs.sort(key=lambda d: d.get("wait_since") or d.get("handoff_at") or d.get("updated") or 0)
    hidden = archived(st)
    kps = [{**k, "url": st.kp_url(k["id"])} for k in st.kps(status="draft") if k["dialog_id"] not in hidden]
    return {"dialogs": with_questions(st, dialogs), "kps": with_questions(st, kps), "now": time.time()}


@router.get("/dialogs", dependencies=[Depends(require_token)])
def dialogs(request: Request, status: str | None = None, q: str | None = None):
    """All dialogs; `q` = search in the id, the masked client text, the agent text and the shown product names."""
    st = _agent(request).store
    from app.api.archive_dialogs import visible  # noqa: PLC0415
    rows = visible(st, st.list_dialogs(status=status))
    if q and q.strip():
        rows = search(st, rows, q)
    return {"dialogs": with_questions(st, with_claims(st, rows)), "now": time.time()}


@router.post("/dialogs/{dialog_id}/claim", dependencies=[Depends(require_token)])
def claim(request: Request, dialog_id: str, body: Claim | None = None,
          x_manager_name: str | None = Header(default=None)):
    """«Взять в работу»: 409 with the holder's name when another manager has the dialog. A claim older than
    CLAIM_TTL_MIN with no manager message after it («бронь истекла») passes to the new manager."""
    st = _agent(request).store
    if not st.get(dialog_id):
        raise HTTPException(404, "нет диалога")
    name = _name(body, x_manager_name)
    _claims_ready(st)
    now = time.time()
    old = _claims(st).get(dialog_id)
    took_over = None
    if old and old["claimed_by"] != name and claim_expired(old, st.messages(dialog_id), now):
        with st.lock:  # the compare on claimed_at keeps two takers from both winning
            cur = st.db.execute("UPDATE manager_claims SET claimed_by=?, claimed_at=? WHERE dialog_id=? AND "
                                "claimed_by=? AND claimed_at=?", (name, now, dialog_id, old["claimed_by"],
                                                                   old["claimed_at"]))
            st.db.commit()
        if cur.rowcount:
            took_over = old["claimed_by"]
    with st.lock:
        st.db.execute("INSERT OR IGNORE INTO manager_claims(dialog_id, claimed_by, claimed_at) VALUES (?,?,?)",
                      (dialog_id, name, now))
        st.db.commit()
        row = st.db.execute("SELECT claimed_by, claimed_at FROM manager_claims WHERE dialog_id=?",
                            (dialog_id,)).fetchone()
    if row[0] != name:
        raise HTTPException(409, f"диалог уже взял в работу менеджер {row[0]}")
    _hold(st, dialog_id, True)  # wave 12: the agent stays silent while a manager holds the dialog
    return {"dialog_id": dialog_id, "claimed_by": row[0], "claimed_at": row[1], "took_over_from": took_over}


def _hold(st, dialog_id: str, on: bool) -> None:
    """Wave 12 (R04b item K): the flag that keeps the agent silent (app/agent/loop.py manager_holds)."""
    st.update_slots(dialog_id, {"mgr_hold": bool(on), "mgr_hold_said": False})


@router.post("/dialogs/{dialog_id}/return", dependencies=[Depends(require_token)])
def return_to_agent(request: Request, dialog_id: str, body: Claim | None = None,
                    x_manager_name: str | None = Header(default=None)):
    """«Вернуть агенту»: the agent answers the next client message again; the claim is released."""
    st = _agent(request).store
    if not st.get(dialog_id):
        raise HTTPException(404, "нет диалога")
    name = _name(body, x_manager_name)
    holder = _claims(st).get(dialog_id)
    if holder and holder["claimed_by"] != name and not claim_expired(holder, st.messages(dialog_id)):
        raise HTTPException(409, f"диалог в работе у менеджера {holder['claimed_by']}")
    _hold(st, dialog_id, False)
    _release(st, dialog_id)
    st.set_status(dialog_id, "open")
    return {"dialog_id": dialog_id, "returned_to_agent": True}


class Close(BaseModel):
    name: str | None = None
    outcome: str | None = None   # sale | refusal | forwarded (optional)


def _record_close(st, dialog_id: str, name: str | None, outcome: str | None) -> None:
    with st.lock:
        st.db.execute(CLOSES_SQL)
        st.db.execute("INSERT OR REPLACE INTO manager_closes(dialog_id, closed_by, closed_at, outcome) VALUES "
                      "(?,?,?,?)", (dialog_id, name, time.time(), outcome))
        st.db.commit()


@router.post("/dialogs/{dialog_id}/close", dependencies=[Depends(require_token)])
def close(request: Request, dialog_id: str, body: Close | None = None,
          x_manager_name: str | None = Header(default=None)):
    """«Закрыть диалог»: state «закрыт менеджером» with an optional outcome; the claim is released. 409 when
    another manager holds a live claim."""
    st = _agent(request).store
    if not st.get(dialog_id):
        raise HTTPException(404, "нет диалога")
    name = _name(Claim(name=body.name if body else None), x_manager_name)
    outcome = (body.outcome if body else None) or None
    if outcome is not None and outcome not in CLOSE_OUTCOMES:
        raise HTTPException(422, "итог: sale, refusal или forwarded")
    holder = _claims(st).get(dialog_id)
    if holder and holder["claimed_by"] != name and not claim_expired(holder, st.messages(dialog_id)):
        raise HTTPException(409, f"диалог в работе у менеджера {holder['claimed_by']}")
    _record_close(st, dialog_id, name, outcome)
    st.set_status(dialog_id, "closed")
    _hold(st, dialog_id, False)
    _release(st, dialog_id)
    return {"dialog_id": dialog_id, "mgr_state": "closed_by_manager", "outcome": outcome}


@router.post("/dialogs/{dialog_id}/release", dependencies=[Depends(require_token)])
def release(request: Request, dialog_id: str, body: Claim | None = None,
            x_manager_name: str | None = Header(default=None)):
    """«Вернуть в очередь»: only the manager who took the dialog."""
    st = _agent(request).store
    if not st.get(dialog_id):
        raise HTTPException(404, "нет диалога")
    name = _name(body, x_manager_name)
    holder = (_claims(st).get(dialog_id) or {}).get("claimed_by")
    if holder and holder != name:
        raise HTTPException(409, f"диалог в работе у менеджера {holder}")
    _release(st, dialog_id)
    return {"dialog_id": dialog_id, "claimed_by": None}


@router.get("/dialogs/{dialog_id}", dependencies=[Depends(require_token)])
def dialog(request: Request, dialog_id: str):
    st = _agent(request).store
    d = st.get(dialog_id)
    if not d:
        raise HTTPException(404, "нет диалога")
    from app.api import kp_customer  # noqa: PLC0415  (imports this module)
    kp = kp_customer.last_kp(st, dialog_id)
    msgs = st.messages(dialog_id)
    with_claims(st, [d])
    d["handoff_summary"] = fix_summary(d.get("handoff_summary"), msgs)
    return {"dialog": d, "messages": msgs, "steps": st.steps(dialog_id),
            "kb_question": kb_question(d.get("handoff_summary"), msgs),
            "kp": {"id": kp["id"], "url": st.kp_url(kp["id"]), "status": kp["status"]} if kp else None,
            "kp_customer": kp_customer.public_customer(kp_customer.get_customer(st, dialog_id))}


@router.post("/dialogs/{dialog_id}/reply", dependencies=[Depends(require_token)])
def reply(request: Request, dialog_id: str, body: Reply, x_manager_name: str | None = Header(default=None)):
    st = _agent(request).store
    d = st.get(dialog_id)
    if not d:
        raise HTTPException(404, "нет диалога")
    question = None
    if body.save_to_kb:
        # checked before the reply goes out, so a refused entry does not send the answer twice on a retry
        question = " ".join((body.question or "").split()) or kb_question(d.get("handoff_summary"),
                                                                          st.messages(dialog_id))
        if len(question) < MIN_KB_QUESTION:
            raise HTTPException(422, f"вопрос для базы знаний: не короче {MIN_KB_QUESTION} знаков")
    if body.send_draft or (not body.text and d["draft"]):
        draft = d["draft"]
        if not draft:
            raise HTTPException(409, "нет черновика")
        text = body.text or draft["text"]
        if draft.get("review"):  # review mode: the same path as «Отправить» of the review queue (number guard, log)
            from app.api import review  # noqa: PLC0415
            edited = " ".join(text.split()) != " ".join((draft.get("text") or "").split())
            if edited and review.foreign_number(text, draft):
                raise HTTPException(422, review.NUMBER_REFUSED.format(num=review.foreign_number(text, draft)))
            review.deliver(st, dialog_id, draft, text, "edited" if edited else "sent",
                           (body.author or x_manager_name or "менеджер")[:80])
            return {"ok": True, "outcome": "edited" if edited else "sent"}
        rendered = {k: v for k, v in draft.items() if k != "meta"}
        rendered["text"] = text
        st.add_message(dialog_id, "assistant", text, meta={**draft.get("meta", {}), "rendered": rendered,
                                                           "approved_by_manager": True})
        st.set_draft(dialog_id, None)
    elif body.text:
        if (d["draft"] or {}).get("review"):  # review mode: the manager wrote his own reply = the draft is rejected
            from app.api import opsdb  # noqa: PLC0415
            st.set_draft(dialog_id, None)
            opsdb.execute(st, "UPDATE review_log SET outcome='rejected', decided=?, author=? WHERE dialog_id=? AND "
                              "outcome='pending'", (time.time(), (x_manager_name or "")[:80] or None, dialog_id))
        st.add_message(dialog_id, "manager", body.text)
    else:
        raise HTTPException(422, "нужен text или send_draft")
    st.mark_manager_replied(dialog_id)
    st.set_status(dialog_id, "closed" if body.close else "open")
    _hold(st, dialog_id, not body.close)  # wave 12: after a manager reply the agent does not answer over him
    if body.close:
        _release(st, dialog_id)
        _record_close(st, dialog_id, (body.author or x_manager_name or "")[:80] or None, None)
    out: dict = {"ok": True}
    if body.save_to_kb:
        answer = body.text or (d["draft"] or {}).get("text")
        if not answer or not question:
            raise HTTPException(422, "для базы знаний нужны вопрос и ответ")
        conflict = kb_conflict(_agent(request), question, answer)
        out["kb_id"] = st.kb_add(question, answer, (body.author or x_manager_name or "менеджер").strip()[:80], dialog_id,
                                 scope=kb_scope(_agent(request), question, st.messages(dialog_id)), conflict=conflict)
        if conflict:
            from app.kb.conflict import flag_label  # noqa: PLC0415
            out["kb_flag"] = flag_label(conflict)
    return out


def kb_conflict(agent, question: str, answer: str) -> dict | None:
    """Wave 16: the official knowledge base entry that a manager's answer contradicts (app/kb/conflict.py), or None.
    The entry is saved either way (organizer, 27.11: no senior approval); a flagged one is never given to a client in
    the manager's words."""
    from app.kb.conflict import find_conflict  # noqa: PLC0415
    try:
        return find_conflict(getattr(agent, "kb", None), question, answer)
    except Exception:  # noqa: BLE001  the check never blocks a save
        log.warning("kb conflict check failed", exc_info=True)
        return None


def kb_scope(agent, question: str, messages: list[dict]) -> list[str]:
    """Wave 15: the vendor of the entry's dialog (its question first, then the client messages), or []: an entry
    about one vendor's product must not answer a question about another product."""
    from app.agent import aftersale  # noqa: PLC0415
    v = aftersale.vendor_of(agent.catalog, question)
    if not v:
        users = " ".join(_masked(m) for m in messages if m.get("role") == "user")
        v = aftersale.vendor_of(agent.catalog, users[-2000:])
    return [v] if v else []


class KBEdit(BaseModel):
    question: str
    answer: str


@router.get("/kb", dependencies=[Depends(require_token)])
def kb_added(request: Request):
    """Knowledge base entries added by managers (question, answer, author, date, uses by the agent, scope)."""
    return {"items": _agent(request).store.kb_added()}


@router.put("/kb/{entry_id}", dependencies=[Depends(require_token)])
def kb_edit(request: Request, entry_id: int, body: KBEdit):
    """«Изменить» on the manager screen: a new question and answer for the entry (masked like a new entry)."""
    q, a = " ".join(body.question.split()), body.answer.strip()
    if len(q) < MIN_KB_QUESTION or len(a) < 2:
        raise HTTPException(422, f"вопрос для базы знаний: не короче {MIN_KB_QUESTION} знаков, ответ не пустой")
    from app.kb.conflict import flag_label  # noqa: PLC0415
    conflict = kb_conflict(_agent(request), q, a)
    if not _agent(request).store.kb_update(entry_id, q, a, conflict=conflict):
        raise HTTPException(404, "нет такой записи")
    return {"ok": True, "flag": flag_label(conflict)}


@router.delete("/kb/{entry_id}", dependencies=[Depends(require_token)])
def kb_remove(request: Request, entry_id: int):
    """«Удалить» on the manager screen: the agent stops giving the answer at once."""
    if not _agent(request).store.kb_delete(entry_id):
        raise HTTPException(404, "нет такой записи")
    return {"ok": True}


@router.post("/kp/{kp_id}/approve", dependencies=[Depends(require_token)])
def approve_kp(request: Request, kp_id: str):
    agent = _agent(request)
    st = agent.store
    if not st.get_kp(kp_id):
        raise HTTPException(404, "нет КП")
    st.approve_kp(kp_id)
    from app.api import kp_customer  # noqa: PLC0415
    rebuilt = True
    try:  # the same id, a new PDF: no draft line, the signature box says the manager signs and stamps
        kp_customer.rebuild_approved(agent, kp_id)
    except Exception as e:  # noqa: BLE001  the status is approved anyway; the draft file stays served
        log.warning("kp approve rebuild %s: %s", kp_id, e)
        rebuilt = False
    kp = st.get_kp(kp_id)
    return {"id": kp_id, "status": "approved", "rebuilt": rebuilt,
            "url": f"{st.kp_url(kp_id)}{'&' if '?' in st.kp_url(kp_id) else '?'}v={kp_customer.version(agent, kp)}"}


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


def cost_units(st, out: dict) -> dict:
    """What the cost tile measures: the mean over the dialogs of this stand that had a turn, the replies (turns) per
    such dialog and the cost of one reply, from the same rows as avg_cost_rub_per_dialog."""
    try:
        from app.api.archive_dialogs import ensure  # noqa: PLC0415
        ensure(st)
        with st.lock:
            active = st.db.execute("SELECT count(*) FROM dialogs WHERE turns > 0 AND id NOT IN "
                                   "(SELECT dialog_id FROM dialog_archive)").fetchone()[0]
    except Exception:  # noqa: BLE001  a store with no dialog table (fakes)
        return {}
    turns = out.get("turns") or 0
    return {"active_dialogs": active,
            "turns_per_dialog": round(turns / active, 1) if active else None,
            "cost_rub_per_turn": round((out.get("cost_rub") or 0.0) / turns, 4) if turns else None}


def state_stats(st, rows: list[dict] | None = None) -> dict:
    """Live counts by manager state (`mgr_states`) and the median agent answer time (`answer_ms_p50`, from the
    per-turn cost rows of the dialogs that are not archived)."""
    if not hasattr(st, "db"):
        return {}
    out: dict = {}
    try:
        from app.api.archive_dialogs import visible  # noqa: PLC0415
        rows = rows if rows is not None else with_claims(st, visible(st, st.list_dialogs(limit=5000)))
        out["mgr_states"] = state_counts(rows)
        out["answered_by_manager"] = sum(1 for r in rows if r.get("mgr_state") in (
            "answered_by_manager", "client_replied", "closed_by_manager"))
    except Exception:  # noqa: BLE001  a store with no dialog table (fakes)
        pass
    try:
        from app.api import opsdb  # noqa: PLC0415
        from app.api.archive_dialogs import archived  # noqa: PLC0415
        hidden = archived(st)
        ms = sorted(r["ms"] for r in opsdb.rows(st, "SELECT dialog_id, ms FROM turn_costs WHERE ms > 0")
                    if r.get("dialog_id") not in hidden)
        if ms:
            mid = len(ms) // 2
            out["answer_ms_p50"] = ms[mid] if len(ms) % 2 else (ms[mid - 1] + ms[mid]) / 2
            out["answer_ms_n"] = len(ms)
    except Exception:  # noqa: BLE001  no cost table yet
        pass
    return out


@router.get("/stats", dependencies=[Depends(require_token)])
def stats(request: Request):
    st = _agent(request).store
    from app.api.archive_dialogs import live_stats  # noqa: PLC0415  (archived dialogs are not in the live stats)
    out = live_stats(st)
    out.update(cost_units(st, out))
    out.update(state_stats(st))
    try:  # pilot exit numbers (review mode) and the daily spend cap
        from app.api import budget, review  # noqa: PLC0415
        review.auto_send_due(st)
        out["review"] = review.stats(st)
        out["budget"] = budget.status(st)
    except Exception:  # noqa: BLE001  a store without the dialog database (tests with fakes)
        pass
    try:  # client signals: «помог / не помог», clicks on «Купить на Store»
        from app.api import client_events  # noqa: PLC0415
        out.update(client_events.counts(st))
    except Exception:  # noqa: BLE001
        pass
    try:  # the model contours of this server, with the number of dialogs in each
        from app.api import opsdb  # noqa: PLC0415
        contours = getattr(_agent(request), "contours", None)
        if contours is not None:
            per = {r["contour"]: int(r["n"]) for r in opsdb.rows(
                st, "SELECT contour, count(*) AS n FROM dialog_contour GROUP BY contour")}
            out["contours"] = [{**c, "dialogs": per.get(c["name"], 0)} for c in contours.info()]
    except Exception:  # noqa: BLE001
        pass
    return out
