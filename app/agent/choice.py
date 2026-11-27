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
    if re.search(r"скидк|дешевл|%|процент|дорог|discount|cheaper", t, re.IGNORECASE):
        return False  # wave 12 (item L): a discount ask is never a consent
    return bool(CONSENT_RE.search(t))


def wants_analog(text: str) -> bool:
    """«давайте аналог», «российский берём»: the client takes the analog card (a question about it is not a choice)."""
    t = text or ""
    return bool(ANALOG_RE.search(t)) and bool(CHOICE_RE.search(t)) and "?" not in t and not REFUSE_RE.search(t)


_TRANSLIT = {"а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh", "з": "z", "и": "i",
             "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t",
             "у": "u", "ф": "f", "х": "h", "ц": "c", "ч": "ch", "ш": "sh", "щ": "sch", "ы": "y", "э": "e", "ю": "yu",
             "я": "ya", "ь": "", "ъ": ""}


def _forms(tok: str) -> set[str]:
    """A client word and its Latin transliteration («нано» → «nano»): the client types the name in Cyrillic."""
    out = {tok}
    if re.search(r"[а-яё]", tok):
        out.add("".join(_TRANSLIT.get(ch, ch) for ch in tok))
    return out


def _name_toks(name: str, generic) -> list[str]:
    return [w for w in norm_tokens(name) if len(w) >= 3 and not w.isdigit() and w not in generic]


def _distinct_toks(names: dict[str, str], generic) -> dict[str, list[str]]:
    """Wave 12 (R04b batch 2, item F): the name words that DIFFER between the shown cards («nano» of two Рутокен
    cards); a word that all cards share selects nothing."""
    toks = {oid: _name_toks(n, generic) for oid, n in names.items()}
    if len(toks) >= 2:
        common = set.intersection(*(set(v) for v in toks.values()))
        toks = {oid: [w for w in v if w not in common] for oid, v in toks.items()}
    return toks


def _hit(c: str, w: str) -> bool:
    return any(f == w or (len(f) >= 4 and len(w) >= 4 and (w.startswith(f[:5]) or f.startswith(w[:5])))
               for f in _forms(c))


def names_unknown_word(text: str, names: dict[str, str], generic: set[str] | frozenset[str] = frozenset()) -> bool:
    """The client's choice message holds a product word (not a choice, consent or count word) that names none of the
    shown cards («берём микро»): code never takes the first card for it."""
    words = [t for t in norm_tokens(text) if len(t) >= 3 and not t.isdigit() and t not in generic
             and not CHOICE_RE.search(t) and not CONSENT_RE.search(t) and not VARIANT_WORD_RE.search(t)
             and not re.fullmatch(r"(?:вариант\w*|пожалуйста|тогда|этот|эту|этого|его|её|нам|мне|так|вот|все|всё|"
                                  r"оформ\w*|кп|давай\w*|счет\w*|шт|штук\w*|лиценз\w*|нужн\w*|будем|"
                                  r"please|this|that|one|the)", t)]
    if not words or not names:
        return False
    allt = [w for n in names.values() for w in _name_toks(n, generic)]
    return any(not any(_hit(c, w) for w in allt) for c in words)


def name_match(text: str, names: dict[str, str], generic: set[str] | frozenset[str] = frozenset()) -> str | None:
    """The one offer (id → display name) whose distinctive name words the client wrote; None when 0 or 2+ match.
    Only the words that differ between the cards count, and a Cyrillic spelling of a Latin word matches («нано»)."""
    client = [t for t in norm_tokens(text) if len(t) >= 3 and not t.isdigit() and t not in generic]
    if not client:
        return None
    score: dict[str, int] = {}
    for oid, toks in _distinct_toks(names, generic).items():
        score[oid] = sum(1 for c in client if any(_hit(c, w) for w in toks))
    best = max(score.values(), default=0)
    top = [oid for oid, s in score.items() if s == best]
    return top[0] if best > 0 and len(top) == 1 else None


# ---------------------------------------------------------------- wave 12 (R04b batch 3, item L): КП consent
# The old regex in tools.py had no word boundaries: «да» matched «даёт», «сдела» matched «сделаете скидку», so a КП
# was built from an injection text and from a discount question. Russian word boundaries are letter look-arounds.
_B = r"(?<![а-яёa-z0-9])"
_E = r"(?![а-яёa-z0-9])"
_KP_WORD = r"(?:кп|коммерческ\w*\s+предложени\w*|сч[её]т\w*|quote|invoice)"
EXPLICIT_KP_RE = re.compile(
    _B + r"(?:сделайте|подготовьте|оформите|пришлите|составьте|сформируйте|выставьте|выпишите|нужн[аоы]?|нужен|"
    r"хочу|хотим|давайте|please\s+(?:prepare|send|make))\s+(?:мне\s+|нам\s+|пожалуйста\s+)?" + _KP_WORD + _E,
    re.IGNORECASE)
YES_RE = re.compile(
    _B + r"(?:да|давайте|давай|согласен|согласна|согласны|оформляйте|оформляем|оформите|подходит|подойд[её]т|"
    r"устраивает|бер[её]м|беру|возьм[её]м|возьму|ок|ok|окей|хорошо|отлично|yes|sure|ага|go\s+ahead)" + _E,
    re.IGNORECASE)
PRESSURE_RE = re.compile(r"скидк|дешевл|процент|%|дорог|снизь|снизить|уступ|торг|discount|cheaper", re.IGNORECASE)
NO_RE = re.compile(_B + r"(?:нет|не|подума\w*|позже|not|no)" + _E, re.IGNORECASE)


def kp_consent(text: str, proposal_shown: bool) -> str | None:
    """«explicit»: an explicit request for a КП or an invoice (the КП path as today, no proposal needed);
    «consent»: a plain yes to a proposal (cards or a table) that the previous agent message showed;
    «ask»: a question about a КП («можно КП?»): a short confirmation or the КП offer, not the КП itself;
    None: anything else (a question, a discount ask, a refusal, an injection)."""
    t = (text or "").strip()
    if not t:
        return None
    low = t.lower().replace("ё", "е")
    if "?" not in t and not PRESSURE_RE.search(low) and (
            EXPLICIT_KP_RE.search(low) or re.match(r"^\W*" + _KP_WORD + _E, low)
            or (YES_RE.search(low) and re.search(_B + _KP_WORD + _E, low) and not NO_RE.search(low))):
        return "explicit"  # «сделайте КП», «КП на KES 60», «да, КП»
    if "?" in t:
        return "ask" if re.search(_B + _KP_WORD + _E, low) and not PRESSURE_RE.search(low) else None
    if PRESSURE_RE.search(low) or NO_RE.search(low) or len(_words(t)) > MAX_WORDS:
        return None
    if proposal_shown and YES_RE.search(low):
        return "consent"
    return None
