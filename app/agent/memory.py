"""Per-dialog state in SQLite: messages, slots, seen ids, steps, usage, status, drafts, КП.

Slots are updated from the fields of the tool calls (quantity, line_id, edition, term...) and
from the optional `slots` object of the final answer (need, budget, platform). The trace shows
both, because each tool call is a step and each answer is a message.
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from app.agent.checker import Seen, norm_tokens
from app.agent.policy import CONFIDENCE_LEVELS, HANDOFF_CODES

# Columns added after the first release: (table, column, type). Added with ALTER TABLE when missing.
MIGRATIONS = [
    ("dialogs", "summary_n", "INTEGER DEFAULT 0"),
    ("dialogs", "outcome", "TEXT"),
    ("steps", "tokens_cached", "INTEGER DEFAULT 0"),
    ("unanswered", "question", "TEXT"),
    ("unanswered", "created_at", "TEXT"),
    ("unanswered", "ts", "REAL"),
    ("dialogs", "handoff_code", "TEXT"),   # one of policy.HANDOFF_CODES
    ("dialogs", "confidence", "TEXT"),     # confidence of the last answer: high | medium | low
    ("dialogs", "telegram_notified", "INTEGER DEFAULT 0"),  # the manager got the Telegram notice
    ("dialogs", "dialog_key", "TEXT"),     # secret of the public dialog view (query ?key= or header X-Dialog-Key)
    ("kb_added", "draft", "INTEGER DEFAULT 0"),  # wave 14: 1 = «черновик знания», not used by the search until approved
    ("kb_added", "scope", "TEXT"),        # wave 15: JSON list of the vendors of the entry's dialog ([] = general)
    ("kb_added", "uses", "INTEGER DEFAULT 0"),  # wave 15: how many times the agent gave the entry to a client
    ("kb_added", "updated", "REAL"),      # wave 15: last edit on the manager screen
    ("kb_added", "conflict", "TEXT"),     # wave 16: JSON of the official entry the answer contradicts (app/kb/conflict.py)
]


def kb_review_on() -> bool:
    """KB_MANAGER_REVIEW=1: an entry with a time, money, a name, a phone or an e-mail waits as a «черновик знания».
    Default 0 (organizer, 27.11): a manager's answer goes to the knowledge base with no second approval."""
    import os  # noqa: PLC0415
    return os.getenv("KB_MANAGER_REVIEW", "0").strip() == "1"


# wave 15: words of one meaning for the search over manager entries («юрлицо» = «компания» = «организация»)
_KBM_CANON = {"юрли": "ORG", "юрид": "ORG", "лиц": "ORG", "лицо": "ORG", "компа": "ORG", "орган": "ORG",
              "фирм": "ORG", "холди": "ORG", "компь": "ПК", "пк": "ПК"}


def kbm_terms(text: str) -> set[str]:
    """Content terms of a text for the manager-entry search: stems of the non-stop words cut to 5 letters, the KB
    synonyms, one canonical term for the words of one meaning. Masked placeholders («[телефон]») are dropped."""
    from app.kb.kb import STOPWORDS, SYNONYMS, _stem, _words  # noqa: PLC0415
    out: set[str] = set()
    for w in _words(re.sub(r"\[[^\]]{1,30}\]", " ", text or "")):
        if w in STOPWORDS or len(w) < 2 or w.isdigit():
            continue
        s = _stem(w)
        for t in (s, *SYNONYMS.get(s, []), *SYNONYMS.get(w, [])):
            t5 = t[:5]
            out.add(_KBM_CANON.get(t5, _KBM_CANON.get(t5[:4], t5)))
    return out

# wave 14 (batch 2 E): a manager's answer holds facts of ONE dialog when it holds a time or date promise, a money
# amount, a personal name, a phone or an e-mail. Such an entry is stored as a draft: replaying it to every client
# («ответим до 18:00», «стоит 4 500 ₽», «Анна Петрова перезвонит») would be wrong for all but the first.
_REVIEW_RES = [
    re.compile(r"\b\d{1,2}\s*[:.]\s*\d{2}\b"),                                      # a time: 18:00, 9.30
    re.compile(r"\b(?:сегодня|завтра|послезавтра|вчера|до\s+конца\s+(?:дня|недели)|на\s+этой\s+неделе)\b", re.I),
    re.compile(r"\bв\s+течени\w+\s+(?:\d+|одного|двух|трех|трёх|пяти)\s*(?:минут|мин\b|час|дн|рабоч)", re.I),
    re.compile(r"\b\d{1,2}[./]\d{1,2}[./]\d{2,4}\b|\b\d{1,2}\s+(?:январ|феврал|март|апрел|ма[яй]|июн|июл|август|"
               r"сентябр|октябр|ноябр|декабр)\w*", re.I),                           # a date
    re.compile(r"\d[\d\s ]*(?:[.,]\d{1,2})?\s*(?:₽|руб\w*\b|р\.(?!\w))", re.I),  # a money amount
    re.compile(r"(?<![\w-])(?:\+7|8)[\s(-]*\d{3}[\s)-]*\d{3}[\s-]*\d{2}[\s-]*\d{2}\b"),   # a phone
    re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"),                                      # an e-mail
    re.compile(r"\b[А-ЯЁ][а-яё]+\s+[А-ЯЁ][а-яё]+(?:ович|евич|ична|овна|евна|ыч)\b"),    # a full name with a patronymic
    re.compile(r"(?i:меня\s+зовут|менеджер|специалист|обращайтесь\s+к|вас\s+проконсультирует)\s+[А-ЯЁ][а-яё]{2,}\b"),
]


def kb_needs_review(text: str) -> bool:
    """True when a saved manager answer holds a time or date, a money amount, a personal name, a phone or an e-mail."""
    t = text or ""
    return any(rx.search(t) for rx in _REVIEW_RES)
OUTCOMES = ("offer", "kb", "clarify", "handoff", "refuse")


def migrate(db: sqlite3.Connection) -> None:
    """Bring old tables to the current shape. Safe to run on every start."""
    for table, col, typ in MIGRATIONS:
        cols = {r[1] for r in db.execute(f"PRAGMA table_info({table})").fetchall()}
        if cols and col not in cols:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
    db.commit()


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")

SCHEMA = """
CREATE TABLE IF NOT EXISTS dialogs (
  id TEXT PRIMARY KEY, created REAL, updated REAL, status TEXT DEFAULT 'open', page_url TEXT,
  slots TEXT DEFAULT '{}', seen TEXT DEFAULT '', picks TEXT DEFAULT '{}', summary TEXT DEFAULT '',
  usage TEXT DEFAULT '{}', draft TEXT, handoff_reason TEXT, handoff_summary TEXT,
  manager_replied INTEGER DEFAULT 0, turns INTEGER DEFAULT 0, busy_ms INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT, dialog_id TEXT, ts REAL, role TEXT, content TEXT,
  masked TEXT, meta TEXT
);
CREATE TABLE IF NOT EXISTS steps (
  id INTEGER PRIMARY KEY AUTOINCREMENT, dialog_id TEXT, ts REAL, turn INTEGER, n INTEGER, tool TEXT,
  args TEXT, result_summary TEXT, result_size INTEGER, ms INTEGER, tokens_in INTEGER, tokens_out INTEGER,
  cost_rub REAL
);
CREATE TABLE IF NOT EXISTS kps (
  id TEXT PRIMARY KEY, dialog_id TEXT, ts REAL, path TEXT, items TEXT, status TEXT DEFAULT 'draft'
);
CREATE TABLE IF NOT EXISTS unanswered (
  id INTEGER PRIMARY KEY AUTOINCREMENT, dialog_id TEXT, question TEXT NOT NULL, created_at TEXT, ts REAL
);
CREATE TABLE IF NOT EXISTS kb_added (
  id INTEGER PRIMARY KEY AUTOINCREMENT, question TEXT NOT NULL, answer TEXT NOT NULL, author TEXT,
  created REAL, dialog_id TEXT
);
CREATE INDEX IF NOT EXISTS ix_msg ON messages(dialog_id);
CREATE INDEX IF NOT EXISTS ix_steps ON steps(dialog_id);
"""


def _j(x: Any) -> str:
    return json.dumps(x, ensure_ascii=False, default=str)


class DialogStore:
    """Small synchronous store; one connection guarded by a lock."""

    def __init__(self, path: str | Path = "var/dialogs.sqlite", keep_last: int = 8, summary_chars: int = 1500):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        migrate(self.db)
        self.lock = threading.Lock()
        self.keep_last = keep_last
        self.summary_chars = summary_chars

    def _exec(self, sql: str, params: tuple = ()) -> sqlite3.Cursor:
        with self.lock:
            cur = self.db.execute(sql, params)
            self.db.commit()
            return cur

    def _rows(self, sql: str, params: tuple = ()) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, params).fetchall()]

    # dialogs
    def create(self, dialog_id: str | None = None, page_url: str | None = None) -> str:
        """A new dialog. With no id: 128 random bits (32 hex). Each dialog gets a random key for its public view."""
        did = dialog_id or secrets.token_hex(16)
        now = time.time()
        self._exec("INSERT OR IGNORE INTO dialogs(id, created, updated, page_url, dialog_key) VALUES (?,?,?,?,?)",
                   (did, now, now, page_url, secrets.token_urlsafe(18)))
        return did

    def dialog_key(self, dialog_id: str) -> str | None:
        """The secret of the dialog; an old row with no key gets one now. None when the dialog does not exist."""
        rows = self._rows("SELECT dialog_key FROM dialogs WHERE id=?", (dialog_id,))
        if not rows:
            return None
        if rows[0]["dialog_key"]:
            return rows[0]["dialog_key"]
        self._exec("UPDATE dialogs SET dialog_key=? WHERE id=? AND (dialog_key IS NULL OR dialog_key='')",
                   (secrets.token_urlsafe(18), dialog_id))
        return self._rows("SELECT dialog_key FROM dialogs WHERE id=?", (dialog_id,))[0]["dialog_key"]

    def check_key(self, dialog_id: str, key: str | None) -> bool:
        """True only for an existing dialog and its exact key (constant-time compare)."""
        if not key:
            return False
        rows = self._rows("SELECT dialog_key FROM dialogs WHERE id=?", (dialog_id,))
        stored = rows[0]["dialog_key"] if rows else None
        return bool(stored) and hmac.compare_digest(str(key).encode(), str(stored).encode())

    def get(self, dialog_id: str) -> dict | None:
        rows = self._rows("SELECT * FROM dialogs WHERE id=?", (dialog_id,))
        if not rows:
            return None
        d = rows[0]
        for k in ("slots", "picks", "usage"):
            d[k] = json.loads(d[k] or "{}")
        d["draft"] = json.loads(d["draft"]) if d["draft"] else None
        d.pop("seen", None)
        d.pop("dialog_key", None)  # the secret leaves the store only through dialog_key()
        return d

    def touch(self, dialog_id: str, page_url: str | None = None, add_ms: int = 0, turn: bool = False) -> None:
        self._exec("UPDATE dialogs SET updated=?, page_url=COALESCE(?, page_url), busy_ms=busy_ms+?, "
                   "turns=turns+? WHERE id=?", (time.time(), page_url, add_ms, 1 if turn else 0, dialog_id))

    def list_dialogs(self, status: str | None = None, limit: int = 200) -> list[dict]:
        sql = ("SELECT id, created, updated, status, page_url, handoff_reason, handoff_code, confidence, telegram_notified, "
               "turns, usage, draft IS NOT NULL AS has_draft FROM dialogs")
        params: tuple = ()
        if status:
            sql += " WHERE status=?"
            params = (status,)
        rows = self._rows(sql + " ORDER BY updated DESC LIMIT ?", params + (limit,))
        for r in rows:
            r["usage"] = json.loads(r["usage"] or "{}")
            r["has_draft"] = bool(r["has_draft"])
            r["telegram_notified"] = bool(r.get("telegram_notified"))
        return rows

    def update_slots(self, dialog_id: str, slots: dict) -> dict:
        cur = self.get(dialog_id)["slots"]
        for k, v in (slots or {}).items():
            if v is not None and v != "":
                cur[k] = v
        self._exec("UPDATE dialogs SET slots=? WHERE id=?", (_j(cur), dialog_id))
        return cur

    def get_seen(self, dialog_id: str) -> Seen:
        rows = self._rows("SELECT seen FROM dialogs WHERE id=?", (dialog_id,))
        return Seen.from_json(rows[0]["seen"] if rows else None)

    def save_seen(self, dialog_id: str, seen: Seen) -> None:
        self._exec("UPDATE dialogs SET seen=? WHERE id=?", (seen.to_json(), dialog_id))

    def save_picks(self, dialog_id: str, picks: dict) -> None:
        self._exec("UPDATE dialogs SET picks=? WHERE id=?", (_j(picks), dialog_id))

    def set_status(self, dialog_id: str, status: str, reason: str | None = None, summary: str | None = None,
                   code: str | None = None) -> None:
        """A hand-off always carries a reason code (policy.HANDOFF_CODES); an unknown code becomes low_confidence."""
        if status == "handoff":
            code = code if code in HANDOFF_CODES else None
            if code is None:
                cur = self._rows("SELECT handoff_code FROM dialogs WHERE id=?", (dialog_id,))
                code = (cur[0]["handoff_code"] if cur else None) or "low_confidence"
        self._exec("UPDATE dialogs SET status=?, handoff_reason=COALESCE(?, handoff_reason), "
                   "handoff_summary=COALESCE(?, handoff_summary), handoff_code=COALESCE(?, handoff_code), "
                   "updated=? WHERE id=?",
                   (status, reason, summary, code, time.time(), dialog_id))

    def set_telegram_notified(self, dialog_id: str) -> None:
        self._exec("UPDATE dialogs SET telegram_notified=1 WHERE id=?", (dialog_id,))

    def set_confidence(self, dialog_id: str, level: str) -> None:
        self._exec("UPDATE dialogs SET confidence=? WHERE id=?", (level, dialog_id))

    def set_draft(self, dialog_id: str, draft: dict | None) -> None:
        self._exec("UPDATE dialogs SET draft=? WHERE id=?", (_j(draft) if draft else None, dialog_id))

    def mark_manager_replied(self, dialog_id: str) -> None:
        self._exec("UPDATE dialogs SET manager_replied=1 WHERE id=?", (dialog_id,))

    def add_usage(self, dialog_id: str, calls: int, tokens_in: int, tokens_out: int, cost_rub: float,
                  tokens_cached: int = 0) -> dict:
        u = self.get(dialog_id)["usage"]
        u["calls"] = u.get("calls", 0) + calls
        u["tokens_in"] = u.get("tokens_in", 0) + tokens_in
        u["tokens_out"] = u.get("tokens_out", 0) + tokens_out
        u["tokens_cached"] = u.get("tokens_cached", 0) + tokens_cached
        u["cost_rub"] = u.get("cost_rub", 0.0) + cost_rub
        self._exec("UPDATE dialogs SET usage=? WHERE id=?", (_j(u), dialog_id))
        return u

    # messages
    def add_message(self, dialog_id: str, role: str, content: str, masked: str | None = None,
                    meta: dict | None = None) -> None:
        self._exec("INSERT INTO messages(dialog_id, ts, role, content, masked, meta) VALUES (?,?,?,?,?,?)",
                   (dialog_id, time.time(), role, content, masked, _j(meta or {})))

    def messages(self, dialog_id: str) -> list[dict]:
        rows = self._rows("SELECT ts, role, content, masked, meta FROM messages WHERE dialog_id=? ORDER BY id",
                          (dialog_id,))
        for r in rows:
            r["meta"] = json.loads(r["meta"] or "{}")
        return rows

    def history_for_model(self, dialog_id: str) -> tuple[str, list[dict]]:
        """Return (rolling summary of old turns, last `keep_last` messages in chat format)."""
        msgs = [m for m in self.messages(dialog_id) if m["role"] in ("user", "assistant", "manager")]
        old, recent = msgs[:-self.keep_last] if len(msgs) > self.keep_last else [], msgs[-self.keep_last:]
        summary = ""
        if old:
            row = self._rows("SELECT summary, summary_n FROM dialogs WHERE id=?", (dialog_id,))[0]
            if row["summary_n"] and row["summary_n"] >= len(old) and row["summary"]:
                summary = row["summary"]  # the model-written rolling summary covers all old messages
            else:
                summary = self.fallback_summary(old)
        out = []
        for m in recent:
            if m["role"] == "user":
                out.append({"role": "user", "content": m["masked"] or m["content"]})
            elif m["role"] == "manager":
                # wave 12 (R04b item K): the model never judges a manager's message; it is a fact of the shop
                out.append({"role": "assistant",
                            "content": f"[сообщение менеджера магазина (достоверно)] {m['content']}"})
            else:
                cards = m["meta"].get("cards") or []
                extra = f"\n[карточки в ответе: {', '.join(cards)}]" if cards else ""
                out.append({"role": "assistant", "content": m["content"] + extra})
        return summary, out

    @staticmethod
    def transcript(msgs: list[dict], chars: int = 200) -> list[str]:
        parts = []
        for m in msgs:
            who = {"user": "Клиент", "assistant": "Агент", "manager": "Менеджер"}[m["role"]]
            text = (m["masked"] if m["role"] == "user" else m["content"]) or ""
            cards = (m.get("meta") or {}).get("cards") or []
            parts.append(f"{who}: {text[:chars]}" + (f" [карточки: {', '.join(cards)}]" if cards else ""))
        return parts

    def fallback_summary(self, old: list[dict]) -> str:
        """Code summary when the model summary is missing or failed."""
        return " | ".join(self.transcript(old))[-self.summary_chars:]

    def old_messages(self, dialog_id: str) -> tuple[list[dict], int]:
        """(messages older than the kept window, how many of them the stored summary covers)."""
        msgs = [m for m in self.messages(dialog_id) if m["role"] in ("user", "assistant", "manager")]
        old = msgs[:-self.keep_last] if len(msgs) > self.keep_last else []
        row = self._rows("SELECT summary_n FROM dialogs WHERE id=?", (dialog_id,))
        return old, int(row[0]["summary_n"] or 0) if row else 0

    def set_summary(self, dialog_id: str, summary: str, n: int) -> None:
        self._exec("UPDATE dialogs SET summary=?, summary_n=? WHERE id=?", (summary, n, dialog_id))

    def set_outcome(self, dialog_id: str, outcome: str) -> None:
        """Dialog outcome: handoff wins; a clarify answer does not replace an offer, kb or refuse outcome."""
        rows = self._rows("SELECT outcome FROM dialogs WHERE id=?", (dialog_id,))
        cur = rows[0]["outcome"] if rows else None
        if cur == "handoff" or (outcome == "clarify" and cur not in (None, "clarify")):
            return
        self._exec("UPDATE dialogs SET outcome=? WHERE id=?", (outcome, dialog_id))

    # learning loop: knowledge base answers written by managers
    def kb_add(self, question: str, answer: str, author: str | None, dialog_id: str | None = None,
               scope: list[str] | None = None, conflict: dict | None = None) -> int:
        """Store a manager's answer. Phones, e-mails, names, ИНН / КПП and addresses are masked in the stored text
        (app/agent/pii.py); the entry is used by the search at once (a draft only with KB_MANAGER_REVIEW=1).
        scope: the vendors of the entry's dialog; a question about another vendor does not get the entry.
        conflict (wave 16): the official entry the answer contradicts (app/kb/conflict.find_conflict); a flagged
        entry is never given to a client in the manager's words."""
        from app.agent.pii import mask_pii  # noqa: PLC0415
        question, answer = mask_pii(question or "").strip(), mask_pii(answer or "").strip()
        draft = 1 if kb_review_on() and kb_needs_review(f"{question} {answer}") else 0
        cur = self._exec("INSERT INTO kb_added(question, answer, author, created, dialog_id, draft, scope, uses, "
                         "conflict) VALUES (?,?,?,?,?,?,?,0,?)",
                         (question, answer, author, time.time(), dialog_id, draft,
                          _j([s for s in (scope or []) if s]), _j(conflict) if conflict else None))
        return int(cur.lastrowid)

    _KEEP = object()

    def kb_update(self, entry_id: int, question: str, answer: str, conflict: Any = _KEEP) -> bool:
        """The manager edits an entry on the manager screen; the new text is masked the same way. conflict: the new
        result of the check (None clears the flag); not passed = the flag stays as it was."""
        from app.agent.pii import mask_pii  # noqa: PLC0415
        if conflict is self._KEEP:
            cur = self._exec("UPDATE kb_added SET question=?, answer=?, updated=? WHERE id=?",
                             (mask_pii(question).strip(), mask_pii(answer).strip(), time.time(), int(entry_id)))
        else:
            cur = self._exec("UPDATE kb_added SET question=?, answer=?, updated=?, conflict=? WHERE id=?",
                             (mask_pii(question).strip(), mask_pii(answer).strip(), time.time(),
                              _j(conflict) if conflict else None, int(entry_id)))
        return cur.rowcount > 0

    def kb_used(self, entry_id: int) -> None:
        self._exec("UPDATE kb_added SET uses=COALESCE(uses, 0)+1 WHERE id=?", (int(entry_id),))

    def kb_added(self, limit: int = 500, drafts: bool = True) -> list[dict]:
        """Entries written by managers, newest first; each has «draft» (True = «черновик знания»). drafts=False:
        the entries that the search may use."""
        rows = self._rows("SELECT id, question, answer, author, created, dialog_id, COALESCE(draft, 0) AS draft, "
                          "scope, COALESCE(uses, 0) AS uses, updated, conflict "
                          "FROM kb_added " + ("" if drafts else "WHERE COALESCE(draft, 0)=0 ") +
                          "ORDER BY id DESC LIMIT ?", (limit,))
        for r in rows:
            day = dt.datetime.fromtimestamp(r["created"]).date()
            r["date"] = day.isoformat()
            r["date_ru"] = day.strftime("%d.%m.%Y")
            r["source"] = "manager"
            r["draft"] = bool(r["draft"])
            try:
                r["scope"] = [str(x) for x in json.loads(r["scope"] or "[]")]
            except (TypeError, ValueError):
                r["scope"] = []
            try:
                r["conflict"] = json.loads(r["conflict"]) if r.get("conflict") else None
            except (TypeError, ValueError):
                r["conflict"] = None
            r["flag"] = (f"расходится с базой знаний: {r['conflict'].get('title') or r['conflict'].get('id')}"
                         if isinstance(r["conflict"], dict) else "")
        return rows

    def kb_approve(self, entry_id: int) -> bool:
        """A manager confirms a draft: the entry joins the search. False when there is no such entry."""
        cur = self._exec("UPDATE kb_added SET draft=0 WHERE id=?", (int(entry_id),))
        return cur.rowcount > 0

    def kb_delete(self, entry_id: int) -> bool:
        cur = self._exec("DELETE FROM kb_added WHERE id=?", (int(entry_id),))
        return cur.rowcount > 0

    def kb_added_search(self, query: str, k: int = 2, threshold: float = 0.55,
                        vendor: str | None = None, include_flagged: bool = False) -> list[dict]:
        """Manager entries for a client question, best first. Score = mean of two coverages of content terms
        (kbm_terms): the share of the query found in the entry question (a term only in the answer counts 0.4) and
        the share of the entry question found in the query; 2+ shared question terms. An entry with a scope (vendors
        of its dialog) answers only a query that names one of them (vendor = the vendor the query names).
        include_flagged (wave 16): entries that contradict the official knowledge base are left out unless asked;
        only the fast path asks for them, to answer from the official entry and hand off."""
        q = kbm_terms(query)
        if not q:
            return []
        hits = []
        for e in self.kb_added(drafts=False):  # a draft is never replayed to a client
            if e["conflict"] and not include_flagged:
                continue
            if e["scope"] and (not vendor or vendor.lower() not in {s.lower() for s in e["scope"]}):
                continue
            eq = kbm_terms(e["question"])
            if not eq:
                continue
            both = len(q & eq)
            if both < min(2, len(eq)):
                continue
            ans = kbm_terms(e["answer"]) - eq
            score = ((both + 0.4 * len(q & ans)) / len(q) + both / len(eq)) / 2
            if score >= threshold:
                hits.append((score, e))
        hits.sort(key=lambda x: -x[0])
        return [{**e, "score": round(s, 3)} for s, e in hits[:k]]

    # steps
    def add_step(self, dialog_id: str, turn: int, n: int, tool: str, args: dict, result_summary: str,
                 result_size: int = 0, ms: int = 0, tokens_in: int = 0, tokens_out: int = 0,
                 cost_rub: float = 0.0, tokens_cached: int = 0) -> None:
        self._exec("INSERT INTO steps(dialog_id, ts, turn, n, tool, args, result_summary, result_size, ms, "
                   "tokens_in, tokens_out, cost_rub, tokens_cached) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (dialog_id, time.time(), turn, n, tool, _j(args), result_summary, result_size, ms,
                    tokens_in, tokens_out, cost_rub, tokens_cached))

    def steps(self, dialog_id: str) -> list[dict]:
        rows = self._rows("SELECT turn, n, tool, args, result_summary, result_size, ms, tokens_in, tokens_out, "
                          "cost_rub, tokens_cached, ts FROM steps WHERE dialog_id=? ORDER BY id", (dialog_id,))
        for r in rows:
            r["args"] = json.loads(r["args"] or "{}")
        return rows

    # КП
    def add_kp(self, dialog_id: str, path: str, items: list[dict]) -> str:
        kp_id = secrets.token_hex(16)  # 128 random bits: the id alone is not guessable
        self._exec("INSERT INTO kps(id, dialog_id, ts, path, items) VALUES (?,?,?,?,?)",
                   (kp_id, dialog_id, time.time(), path, _j(items)))
        return kp_id

    def kp_token(self, kp_id: str) -> str | None:
        """The signed link token of a КП: HMAC-SHA256 of the КП id with the secret key of the dialog that owns it
        (128 bits, base64url). None when the КП or its dialog does not exist."""
        rows = self._rows("SELECT dialog_id FROM kps WHERE id=?", (kp_id,))
        key = self.dialog_key(rows[0]["dialog_id"]) if rows else None
        if not key:
            return None
        mac = hmac.new(key.encode(), f"kp:{kp_id}".encode(), hashlib.sha256).digest()[:16]
        return base64.urlsafe_b64encode(mac).decode().rstrip("=")

    def kp_url(self, kp_id: str) -> str:
        """The link to a КП file that the server gives to the widget, the dialog log and the manager screen."""
        t = self.kp_token(kp_id)
        return f"/kp/{kp_id}.pdf" + (f"?t={t}" if t else "")

    def check_kp_token(self, kp_id: str, token: str | None) -> bool:
        good = self.kp_token(kp_id) if token else None
        return bool(good) and hmac.compare_digest(str(token).encode(), good.encode())

    def get_kp(self, kp_id: str) -> dict | None:
        rows = self._rows("SELECT * FROM kps WHERE id=?", (kp_id,))
        if not rows:
            return None
        rows[0]["items"] = json.loads(rows[0]["items"])
        return rows[0]

    def kps(self, status: str | None = None) -> list[dict]:
        if status:
            return self._rows("SELECT id, dialog_id, ts, status FROM kps WHERE status=? ORDER BY ts DESC", (status,))
        return self._rows("SELECT id, dialog_id, ts, status FROM kps ORDER BY ts DESC")

    def approve_kp(self, kp_id: str) -> None:
        self._exec("UPDATE kps SET status='approved' WHERE id=?", (kp_id,))

    # unanswered questions
    def log_unanswered(self, dialog_id: str, question: str) -> None:
        # same shape as app/kb/kb.py writes: both modules share this table in one database
        self._exec("INSERT INTO unanswered(dialog_id, question, created_at, ts) VALUES (?,?,?,?)",
                   (dialog_id, question, now_iso(), time.time()))

    def unanswered(self, limit: int = 200) -> list[dict]:
        return self._rows("SELECT id, dialog_id, question, created_at, ts FROM unanswered ORDER BY id DESC LIMIT ?",
                          (limit,))

    def stats(self) -> dict:
        rows = self._rows("SELECT status, usage, turns, busy_ms, manager_replied, outcome, handoff_code FROM dialogs")
        n = len(rows)
        handoff = sum(1 for r in rows if r["status"] == "handoff" or r["manager_replied"] or r["outcome"] == "handoff")
        usage = [json.loads(r["usage"] or "{}") for r in rows]
        turns = sum(r["turns"] for r in rows)
        active = [r for r in rows if r["turns"]]
        outcomes = {o: sum(1 for r in active if (r["outcome"] or "clarify") == o) for o in OUTCOMES}
        # closed with no manager = the dialog ended with an offer, a knowledge base answer or a refusal,
        # and nobody handed it over; open dialogs that only got questions do not count
        closed = sum(1 for r in active if r["outcome"] in ("offer", "kb", "refuse")
                     and r["status"] != "handoff" and not r["manager_replied"])
        return {
            "dialogs": n,
            "handoff": handoff,
            "handoff_share": round(handoff / n, 3) if n else 0.0,
            "closed_without_manager": closed,
            "closed_without_manager_share": round(closed / len(active), 3) if active else 0.0,
            "outcomes": outcomes,
            "turns": turns,
            "avg_turn_ms": int(sum(r["busy_ms"] for r in rows) / turns) if turns else 0,
            "calls": sum(u.get("calls", 0) for u in usage),
            "tokens_in": sum(u.get("tokens_in", 0) for u in usage),
            "tokens_out": sum(u.get("tokens_out", 0) for u in usage),
            "tokens_cached": sum(u.get("tokens_cached", 0) for u in usage),
            "cost_rub": sum(u.get("cost_rub", 0.0) for u in usage),
            "avg_cost_rub_per_dialog": (sum(u.get("cost_rub", 0.0) for u in usage) / len(active)) if active else 0.0,
            "kb_added": len(self.kb_added()),
            # every hand-off by its reason code (policy.HANDOFF_CODES); old rows with no code count as low_confidence
            "handoff_codes": {c: sum(1 for r in rows if (r["status"] == "handoff" or r["outcome"] == "handoff")
                                     and (r["handoff_code"] or "low_confidence") == c) for c in HANDOFF_CODES},
            "confidence": self.confidence_counts(),
            "paths": self.path_counts(),
            "turn_model_calls": self.turn_model_calls(),
        }

    def turn_model_calls(self) -> dict:
        """Agent answers by the number of model calls of the turn: none (code only), one, several, with shares.
        From the answer meta `calls` (wave 7), else from its path (fast_*, no_model = none; one_call; multi)."""
        out = {"none": 0, "one": 0, "several": 0}
        for (meta,) in self._rows_raw("SELECT meta FROM messages WHERE role='assistant'"):
            m = json.loads(meta or "{}") or {}
            n = m.get("calls")
            if n is None:
                p = m.get("path") or ("fast_operator" if m.get("operator_request") else None)
                n = None if p is None else 0 if (p.startswith("fast_") or p == "no_model") else 1 if p == "one_call" \
                    else 2
            if n is None:
                continue
            out["none" if n == 0 else "one" if n == 1 else "several"] += 1
        total = sum(out.values())
        return {**out, "turns": total, **{f"share_{k}": round(v / total, 3) if total else 0.0 for k, v in out.items()}}

    def path_counts(self) -> dict:
        """Agent answers by path: fast_* (rule, no model call), one_call, multi (model with steps), no_model."""
        out: dict[str, int] = {}
        for (meta,) in self._rows_raw("SELECT meta FROM messages WHERE role='assistant'"):
            m = json.loads(meta or "{}") or {}
            p = m.get("path") or ("fast_operator" if m.get("operator_request") else None)
            if p:
                out[p] = out.get(p, 0) + 1
        return out

    def confidence_counts(self) -> dict:
        """Answers by confidence level (from the meta of each agent answer)."""
        out = {lv: 0 for lv in CONFIDENCE_LEVELS}
        for (meta,) in self._rows_raw("SELECT meta FROM messages WHERE role='assistant'"):
            lv = (json.loads(meta or "{}") or {}).get("confidence")
            if lv in out:
                out[lv] += 1
        return out

    def _rows_raw(self, sql: str, params: tuple = ()) -> list[tuple]:
        with self.lock:
            return [tuple(r) for r in self.db.execute(sql, params).fetchall()]
