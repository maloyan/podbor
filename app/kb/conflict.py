"""Wave 16 (juror round R06, item 6): a manager's saved answer against the official knowledge base.

The organizer (27.11): a manager's answer goes into the knowledge base with no senior approval, and the agent uses it at
once. This module is the code check at save time. find_conflict(kb, question, answer) returns the official entry that
the answer contradicts, or None. A contradiction is:
- a discount promise above the 5 % coupon rule: a percent above 5 near «скидк», a coupon code other than the 5 % code,
  or a discount «на любой товар» / «на все товары» (official entry «discounts»);
- a number of one kind (money, percent, days) that the official text of the same topic also gives, with another value;
- «платно» where the official text of the topic says «бесплатно», or a money amount for electronic delivery, which the
  official text describes as an e-mail with the key and no fee.
The topic = the official entries and help-page chunks that the knowledge base search returns for the entry question.
A flagged entry is kept (the manager sees «расходится с базой знаний: <title>»); the agent answers from the official
entry and hands the question to a manager (app/agent/loop.py, _kbm_answer).
"""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Any

TOPIC_SCORE = 0.5        # an official hit of the entry question at or above this score is the same topic
FLAG_PREFIX = "расходится с базой знаний: "

_MONEY_RE = re.compile(r"(\d[\d\s ]*(?:[.,]\d{1,2})?)\s*(?:₽|руб\w*\b|р\.(?!\w))", re.I)
_PCT_RE = re.compile(r"(\d{1,3}(?:[.,]\d+)?)\s*%")
_DAYS_RE = re.compile(r"(\d{1,3})\s*(?:\(\w+\)\s*)?(?:рабоч\w*\s+|календарн\w*\s+)?(?:дн[яей]\w*|день)\b", re.I)
_DISCOUNT_RE = re.compile(r"скидк", re.I)
_ANY_ITEM_RE = re.compile(r"на\s+(?:любой\s+товар|любые\s+товары|все\s+товары|всё|весь\s+каталог|любую\s+покупку)",
                          re.I)
_COUPON_RE = re.compile(r"(?:купон\w*|промокод\w*|кодов\w+\s+слов\w*)\s*[«\"']?([A-Za-z0-9_-]{3,20})", re.I)
_PAID_RE = re.compile(r"(?<!бес)платн\w*", re.I)
_FREE_RE = re.compile(r"бесплатн\w*", re.I)
_ELECTRONIC_RE = re.compile(r"электронн\w*\s+(?:доставк|лиценз|ключ)|(?:доставк\w*|отправк\w*)\s+(?:электронн|ключ)",
                            re.I)


def _num(s: str) -> Decimal | None:
    try:
        return Decimal(re.sub(r"[\s ]", "", s).replace(",", "."))
    except InvalidOperation:
        return None


def numbers(text: str) -> dict[str, set[Decimal]]:
    """Money amounts, percents and day counts of a text, by kind."""
    t = text or ""
    out: dict[str, set[Decimal]] = {"money": set(), "pct": set(), "days": set()}
    for kind, rx in (("money", _MONEY_RE), ("pct", _PCT_RE), ("days", _DAYS_RE)):
        for m in rx.finditer(t):
            v = _num(m.group(1))
            if v is not None:
                out[kind].add(v)
    return out


def _coupon_code() -> str:
    from app.agent.policy import coupon_code  # noqa: PLC0415
    return coupon_code()


def _coupon_pct() -> Decimal:
    from app.agent.policy import COUPON_PERCENT  # noqa: PLC0415
    return Decimal(COUPON_PERCENT)


def _official(kb: Any, eid: str, title: str | None = None) -> dict | None:
    e = kb.entry(eid) if hasattr(kb, "entry") else None
    if not e:
        return None
    return {"id": eid, "title": title or e.get("source_title") or eid, "text": e["answer"],
            "url": e.get("source_url")}


def discount_conflict(kb: Any, answer: str) -> dict | None:
    """A discount promise above the 5 % coupon rule: the official entry «discounts», or None."""
    a = answer or ""
    if not _DISCOUNT_RE.search(a):
        return None
    why = None
    big = [p for p in numbers(a)["pct"] if p > _coupon_pct()]
    if big:
        why = f"скидка {big[0]:f} % выше правила 5 %".replace(".", ",")
    elif _ANY_ITEM_RE.search(a):
        why = "скидка на любой товар"
    else:
        codes = [m.group(1) for m in _COUPON_RE.finditer(a) if m.group(1).upper() != _coupon_code().upper()]
        if codes:
            why = f"купон {codes[0]} вне правила 5 %"
    if not why:
        return None
    off = _official(kb, "discounts") or {"id": "discounts", "title": "Скидки",
                                         "text": "Скидка 5 % по купону; больше согласует менеджер.", "url": None}
    return {**off, "why": why}


def _topic(kb: Any, question: str) -> list[dict]:
    """Official texts of the question's topic: curated entries first, then help-page chunks."""
    out = []
    try:
        hits = kb.search(question, k=4)
    except Exception:  # noqa: BLE001  a broken search never blocks a save
        return []
    chunks = getattr(kb, "_chunk_by_id", {}) or {}
    for h in hits:
        if h.score < TOPIC_SCORE or getattr(h, "handoff", False):
            continue
        if h.kind == "entry":
            e = kb.entry(h.id) if hasattr(kb, "entry") else None
            text = (e or {}).get("answer") or h.answer
            out.append({"id": h.id, "kind": "entry", "title": h.source_title, "text": text, "url": h.source_url})
        else:
            c = chunks.get(h.id) or {}
            out.append({"id": h.id, "kind": "page", "title": h.source_title, "text": c.get("text") or h.answer,
                        "url": h.source_url})
    return out


def find_conflict(kb: Any, question: str, answer: str) -> dict | None:
    """The official entry that a manager's answer contradicts: {id, title, text, url, why}, or None.
    id is a curated entry id when the topic has one (the agent answers from it), else a help-page chunk id."""
    if kb is None:
        return None
    d = discount_conflict(kb, answer)
    if d:
        return d
    topic = _topic(kb, question)
    if not topic:
        return find_covered(kb, question, answer)
    head = next((t for t in topic if t["kind"] == "entry"), topic[0])

    def hit(why: str, src: dict | None = None) -> dict:
        base = head if head["kind"] == "entry" else (src or head)
        return {"id": base["id"], "title": base["title"], "text": " ".join(str(base["text"]).split()),
                "url": base.get("url"), "why": why}

    mine = numbers(answer)
    for kind, label in (("money", "сумма"), ("pct", "процент"), ("days", "срок")):
        if not mine[kind]:
            continue
        for t in topic:
            theirs = numbers(t["text"])[kind]
            if theirs and not (mine[kind] & theirs):
                return hit(f"{label} {sorted(mine[kind])[0]:f} не совпадает со справкой магазина", t)
    official = " ".join(t["text"] for t in topic)
    if _PAID_RE.search(answer or "") and _FREE_RE.search(official) and not _FREE_RE.search(answer or ""):
        return hit("в справке магазина указано «бесплатно»")
    if (mine["money"] or _PAID_RE.search(answer or "")) and _ELECTRONIC_RE.search(f"{question} {answer}") \
            and any(t["id"] == "electronic_delivery_time" for t in topic):
        return hit("электронная доставка: в справке магазина ключ приходит на e-mail, платы нет")
    return find_covered(kb, question, answer)


def official_answers(kb: Any, question: str) -> dict | None:
    """Wave 21 (R07 item 5): the curated official entry that answers the question by itself (score at or above
    OFFICIAL_SCORE), or None. Then the official entry wins over a manager's entry on the same question."""
    try:
        hits = kb.search(question, k=3)
    except Exception:  # noqa: BLE001
        return None
    for h in hits:
        if h.kind == "entry" and h.score >= OFFICIAL_SCORE:
            e = kb.entry(h.id) if hasattr(kb, "entry") else None
            return {"id": h.id, "title": h.source_title, "text": (e or {}).get("answer") or h.answer,
                    "url": h.source_url}
    return None


def find_covered(kb: Any, question: str, answer: str) -> dict | None:
    """Wave 21: a manager's entry on a topic that the shop's official knowledge base already answers, with no number
    to compare («через ЭДО документы не отправляем», «принимаем карты иностранных банков»): the official entry that
    covers it ({..., kind: covered}), or None. The question alone answered by an official entry, or the question and
    the answer both pointing at the same official entry, is the same topic."""
    if kb is None:
        return None
    off = official_answers(kb, question)
    if off is None:
        try:
            qh = [h for h in kb.search(question, k=3) if h.kind == "entry" and h.score >= PAIR_SCORE]
            ah = {h.id for h in kb.search(answer, k=3) if h.kind == "entry" and h.score >= PAIR_SCORE}
        except Exception:  # noqa: BLE001
            return None
        same = next((h for h in qh if h.id in ah), None)
        if same is None:
            return None
        e = kb.entry(same.id) if hasattr(kb, "entry") else None
        off = {"id": same.id, "title": same.source_title, "text": (e or {}).get("answer") or same.answer,
               "url": same.source_url}
    return {**off, "text": " ".join(str(off["text"]).split()), "why": "тема есть в справке магазина",
            "kind": "covered"}


OFFICIAL_SCORE = 0.6     # wave 21: an official entry at or above this score answers the question by itself
PAIR_SCORE = 0.3       # wave 21: question and answer both hit the same official entry at or above this score
COVERED_PREFIX = "тема есть в справке магазина: "


def flag_label(conflict: dict | None) -> str:
    """The line of the manager list: «расходится с базой знаний: <title>» (or «тема есть в справке магазина: <title>»
    for a covered topic), or ""."""
    if not conflict:
        return ""
    prefix = COVERED_PREFIX if conflict.get("kind") == "covered" else FLAG_PREFIX
    return f"{prefix}{conflict.get('title') or conflict.get('id')}"
