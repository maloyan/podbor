"""Manager endpoints (header X-Manager-Token)."""
from __future__ import annotations

import hmac
import os
import re
import time

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel

router = APIRouter(prefix="/api/manager")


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


def fix_summary(summary: str | None, messages: list[dict]) -> str | None:
    """«Клиенту нужно сейчас: задача не названа» when the client did write a request: show the first client message."""
    if not summary or NO_TASK not in summary:
        return summary
    first = next((" ".join(_masked(x).split()) for x in messages if x.get("role") == "user"
                  and not _is_consent(_masked(x))), "")
    if not first:
        return summary
    if f"Открытый вопрос клиента: «{first[:300]}»" in summary:
        return summary.replace(NO_TASK, "см. открытый вопрос клиента", 1)
    return summary.replace(NO_TASK, "«" + first[:200] + "» (первое сообщение клиента)", 1)


def _low_conf(row: dict) -> dict:
    if row.get("handoff_code") in LOW_CODES and row.get("status") == "handoff":
        row["confidence"] = "low"
    return row


def with_claims(st, rows: list[dict]) -> list[dict]:
    """claimed_by / claimed_at, handoff_at (for the dialogs in the queue) and the corrected confidence label."""
    claims = _claims(st) if rows and hasattr(st, "db") else {}
    for r in rows:
        did = r.get("dialog_id") or r.get("id")
        c = claims.get(did) or {}
        r["claimed_by"], r["claimed_at"] = c.get("claimed_by"), c.get("claimed_at")
        if r.get("status") == "handoff" and did:
            r["handoff_at"] = handoff_at(st.messages(did)) or r.get("updated")
        _low_conf(r)
    return rows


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
    dialogs = with_claims(st, [d for d in st.list_dialogs() if d["status"] == "handoff" or d["has_draft"]])
    # the oldest waiting dialog first (a draft with no hand-off waits since its last update)
    dialogs.sort(key=lambda d: d.get("handoff_at") or d.get("updated") or 0)
    kps = [{**k, "url": st.kp_url(k["id"])} for k in st.kps(status="draft")]
    return {"dialogs": with_questions(st, dialogs), "kps": with_questions(st, kps), "now": time.time()}


@router.get("/dialogs", dependencies=[Depends(require_token)])
def dialogs(request: Request, status: str | None = None, q: str | None = None):
    """All dialogs; `q` = search in the id, the masked client text, the agent text and the shown product names."""
    st = _agent(request).store
    rows = st.list_dialogs(status=status)
    if q and q.strip():
        rows = search(st, rows, q)
    return {"dialogs": with_questions(st, with_claims(st, rows)), "now": time.time()}


@router.post("/dialogs/{dialog_id}/claim", dependencies=[Depends(require_token)])
def claim(request: Request, dialog_id: str, body: Claim | None = None,
          x_manager_name: str | None = Header(default=None)):
    """«Взять в работу»: 409 with the holder's name when another manager has the dialog."""
    st = _agent(request).store
    if not st.get(dialog_id):
        raise HTTPException(404, "нет диалога")
    name = _name(body, x_manager_name)
    _claims_ready(st)
    now = time.time()
    with st.lock:
        st.db.execute("INSERT OR IGNORE INTO manager_claims(dialog_id, claimed_by, claimed_at) VALUES (?,?,?)",
                      (dialog_id, name, now))
        st.db.commit()
        row = st.db.execute("SELECT claimed_by, claimed_at FROM manager_claims WHERE dialog_id=?",
                            (dialog_id,)).fetchone()
    if row[0] != name:
        raise HTTPException(409, f"диалог уже взял в работу менеджер {row[0]}")
    return {"dialog_id": dialog_id, "claimed_by": row[0], "claimed_at": row[1]}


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
    if body.close:
        _release(st, dialog_id)
    out: dict = {"ok": True}
    if body.save_to_kb:
        answer = body.text or (d["draft"] or {}).get("text")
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
    st = _agent(request).store
    out = st.stats()
    try:  # pilot exit numbers (review mode) and the daily spend cap
        from app.api import budget, review  # noqa: PLC0415
        review.auto_send_due(st)
        out["review"] = review.stats(st)
        out["budget"] = budget.status(st)
    except Exception:  # noqa: BLE001  a store without the dialog database (tests with fakes)
        pass
    return out
