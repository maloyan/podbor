"""The client picks a variant: parsing by code, no model.

- `parse_ordinal`: «давайте первый вариант», «второй», «вариант 2», «the first one» → 1, 2 ...; None when the message
  is a question or the ordinal word is not about a variant («в первый раз», «на первый год»).
- `is_consent`: «да, подходит, оформляйте», «согласен», «давайте КП»; never a question or a refusal.
- `wants_analog`: «давайте аналог», «российский берём» (a choice of the analog card, not a question about it).
- `name_match`: the one shown offer whose name words the client wrote («давайте Dr.Web»).
The loop (app/agent/loop.py, `_fast_choice`) resolves these against the stored proposal order and builds the КП.
"""
from __future__ import annotations

import re

from app.agent.checker import is_sentence, norm_tokens  # noqa: F401  (is_sentence re-exported for the tests)

ORD_WORDS = [
    (1, re.compile(r"\bперв\w*|\b1\s*-?\s*(?:й|ый|ое|ая|ого)\b|\bthe\s+first\b|\bfirst\s+(?:one|option|variant)\b",
                   re.IGNORECASE)),
    (2, re.compile(r"\bвтор\w*|\b2\s*-?\s*(?:й|ой|ое|ая|ого)\b|\bthe\s+second\b|\bsecond\s+(?:one|option|variant)\b",
                   re.IGNORECASE)),
    (3, re.compile(r"\bтрет\w*|\b3\s*-?\s*(?:й|ий|ье|ья|его)\b|\bthe\s+third\b|\bthird\s+(?:one|option|variant)\b",
                   re.IGNORECASE)),
]
VARIANT_NUM_RE = re.compile(r"(?:вариант\w*|опци\w*|позици\w*|номер|option|variant)\s*(?:№\s*)?(\d)\b|№\s*(\d)\b",
                            re.IGNORECASE)
VARIANT_WORD_RE = re.compile(r"вариант|опци|позици|option|variant|one\b", re.IGNORECASE)
# an ordinal word that is not about a variant: «в первый раз», «на первый год», «второй сервер»
NOT_VARIANT_RE = re.compile(r"\b(?:перв|втор|трет)\w*\s+(?:раз|год\w*|месяц\w*|квартал\w*|день|дня|срок\w*|очеред\w*|"
                            r"этап\w*|сервер\w*|офис\w*|филиал\w*|компьютер\w*|пк|ноутбук\w*|лиценз\w*)", re.IGNORECASE)
CHOICE_RE = re.compile(r"давай\w*|бер[её]м|беру|возьм\w*|выбира\w*|выбер\w*|подход\w*|подойд\w*|оформ\w*|устраива\w*|"
                       r"согла\w*|\bок\b|\bok\b|\btake\b|\bchoose\b|go\s+with|let'?s", re.IGNORECASE)
CONSENT_RE = re.compile(r"^\W*(?:да|ок|ok|окей|хорошо|отлично|согласен|согласна|согласны|yes|sure|ага)\b|оформ\w*|"
                        r"подготов\w*|\bкп\b|коммерческ\w*\s+предлож|бер[её]м|беру|возьм\w*|согла\w*|подход\w*|"
                        r"подойд\w*|устраива\w*|go\s+ahead|\bquote\b", re.IGNORECASE)
REFUSE_RE = re.compile(r"\bне\s+(?:подход|подойд|устраива|надо|нужн|оформ|хоч|согла|бер)\w*|^\W*нет\b|\bне\s+сейчас|"
                       r"\bподума\w*|\bпозже\b|\bnot\b|\bno\b", re.IGNORECASE)
ANALOG_RE = re.compile(r"аналог|российск|отечествен|импортозамещ", re.IGNORECASE)
MAX_WORDS = 14


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", text or "")


def parse_ordinal(text: str) -> int | None:
    """The variant number the client chose, or None."""
    t = (text or "").strip()
    if not t or "?" in t or len(_words(t)) > MAX_WORDS or REFUSE_RE.search(t):
        return None
    m = VARIANT_NUM_RE.search(t)
    if m:
        return int(m.group(1) or m.group(2))
    if NOT_VARIANT_RE.search(t):
        return None
    found = {n for n, rx in ORD_WORDS if rx.search(t)}
    if len(found) != 1:
        return None
    if VARIANT_WORD_RE.search(t) or len(_words(t)) <= 5 or CHOICE_RE.search(t):
        return found.pop()
    return None


def is_consent(text: str) -> bool:
    """A plain yes to the shown offer or to the КП: no question, no refusal, short."""
    t = (text or "").strip()
    if not t or "?" in t or len(_words(t)) > MAX_WORDS or REFUSE_RE.search(t):
        return False
    return bool(CONSENT_RE.search(t))


def wants_analog(text: str) -> bool:
    """«давайте аналог», «российский берём»: the client takes the analog card (a question about it is not a choice)."""
    t = text or ""
    return bool(ANALOG_RE.search(t)) and bool(CHOICE_RE.search(t)) and "?" not in t and not REFUSE_RE.search(t)


def name_match(text: str, names: dict[str, str], generic: set[str] | frozenset[str] = frozenset()) -> str | None:
    """The one offer (id → display name) whose distinctive name words the client wrote; None when 0 or 2+ match."""
    client = [t for t in norm_tokens(text) if len(t) >= 4 and not t.isdigit() and t not in generic]
    if not client:
        return None
    score: dict[str, int] = {}
    for oid, name in names.items():
        toks = [w for w in norm_tokens(name) if len(w) >= 4 and not w.isdigit() and w not in generic]
        score[oid] = sum(1 for c in client if any(w.startswith(c[:5]) or c.startswith(w[:5]) for w in toks))
    best = max(score.values(), default=0)
    top = [oid for oid, s in score.items() if s == best]
    return top[0] if best > 0 and len(top) == 1 else None
