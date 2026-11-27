"""Wave 11: code checks of the money and the counts in the final text, and of the card set of one answer.

Pure functions, no model, no I/O. The juror round R04 of 2026-11-27 found three defects that passed the checker:
- record 102967: «Для 2 рабочих мест итог: 7 600 ₽, по 7 600 ₽ за место» next to a card of quantity 1 (the amount
  was the card total, the count was not the card's count);
- «Цена со скидкой показана в карточке» with no card in the answer;
- a total of 20 500 000 ₽ (a load balancer × 20 users) and 51 980 000 ₽ (a holding CMS × 20 people) on the cards.

Rules:
1. Every amount in the text (digits next to ₽ / руб.) equals a price, a total, a price or total after the 5 % coupon,
   or a sum of the totals of the cards of the SAME answer. A sentence with another amount is cut.
2. A sentence with an amount and a count «для N <единиц>» (or «N шт.», «на N мест») is cut when N is not the quantity
   or the covered count of a card of the answer.
3. A sentence that points at a card («показана в карточке», «в карточке ниже») is cut when the answer has no card.
4. The card set: no card total above the ceiling; no card whose total is more than 10 times the lowest total of the
   other cards of the answer (one variant stays, the text says that only one fits).
"""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from itertools import combinations
from typing import Any, Iterable

from app.agent import compose

COUPON = Decimal("0.95")
AMOUNT_RE = re.compile(r"(?<![\d,.])(\d{1,3}(?:[  ]\d{3})+|\d+)(?:,(\d{1,2}))?\s*(?:₽|руб\w*\.?|р\.)", re.IGNORECASE)
COUNT_RE = re.compile(
    r"(?:\bдля\s+|\bна\s+|\bx\s*|×\s*)(\d{1,6})\s+(?:[а-яё]+\s+){0,1}?(?:рабоч\w+\s+мест\w*|мест\w*|пк\b|компьютер\w*|"
    r"пользовател\w*|сотрудник\w*|узл\w*|устройств\w*|лиценз\w*|шт\b|штук\w*|ящик\w*|человек\w*|подключени\w*)"
    r"|(?<![\d,.])(\d{1,6})\s*(?:шт\b|штук\w*)", re.IGNORECASE)
CARD_POINTER_RE = re.compile(r"показан\w*\s+в\s+карточк|в\s+карточк\w*\s+(?:ниже|выше)|карточк\w*\s+ниже|"
                             r"(?:цен\w*|сумм\w*)\s+(?:указан\w*\s+)?в\s+карточк", re.IGNORECASE)
RATIO_MAX = Decimal(10)
# code lines whose amount is a difference or the client's own number («выше бюджета на 32 500 ₽», «бюджет до 150 000 ₽»)
EXEMPT_RE = re.compile(r"бюджет", re.IGNORECASE)


def _dec(x: Any) -> Decimal | None:
    if x in (None, ""):
        return None
    s = str(x).replace("₽", "").replace(" ", "").replace(" ", "").replace(",", ".").strip()
    try:
        return Decimal(s).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return None


def amounts(text: str) -> list[Decimal]:
    """The money amounts written in the text (rendered form «7 600 ₽», «33 182,10 ₽»)."""
    out = []
    for m in AMOUNT_RE.finditer(text or ""):
        whole = re.sub(r"\D", "", m.group(1))
        v = _dec(whole + ("." + m.group(2) if m.group(2) else ""))
        if v is not None:
            out.append(v)
    return out


def allowed_amounts(cards: Iterable[dict]) -> set[Decimal]:
    """Prices, totals, the coupon forms of both, and sums of the totals of any group of cards (a bundle, a list)."""
    cards = list(cards or [])
    out: set[Decimal] = set()
    totals: list[Decimal] = []
    for c in cards:
        for k in ("price", "total", "price_after_coupon", "total_after_coupon", "unit_price"):
            v = _dec(c.get(k))
            if v is not None:
                out.add(v)
                out.add((v * COUPON).quantize(Decimal("0.01")))
                out.add((v - v * COUPON).quantize(Decimal("0.01")))  # the discount itself
        t = _dec(c.get("total")) or _dec(c.get("price"))
        if t is not None:
            totals.append(t)
    for r in range(2, min(len(totals), 5) + 1):
        for grp in combinations(totals, r):
            s = sum(grp, Decimal(0)).quantize(Decimal("0.01"))
            out.add(s)
            out.add((s * COUPON).quantize(Decimal("0.01")))
    return out


def _close(v: Decimal, allowed: set[Decimal]) -> bool:
    return any(abs(v - a) <= Decimal("1.00") for a in allowed)


def card_counts(cards: Iterable[dict]) -> set[int]:
    out: set[int] = set()
    for c in cards or []:
        for k in ("quantity", "covers"):
            try:
                if c.get(k) not in (None, ""):
                    out.add(int(c[k]))
            except (TypeError, ValueError):
                pass
    return out


# ---------------------------------------------------------------- wave 12 (R04b batch 2, item A): amount binding
# Record 101699: «Secret Net LSP … 7 шт. — 3 700 ₽», where 3 700 ₽ is the price of the КриптоПро card of the same
# answer. An amount is bound to the product named before it in the same sentence (else the one named after it) and must
# equal THAT card's price, total or coupon form, or a sum of several cards (a variant or a list total). A count next to
# it must be that card's quantity. An amount in a sentence that names a product with no card in the answer is cut.
_TOK_RE = re.compile(r"[A-Za-zА-Яа-яЁё0-9]+(?:[.\-][A-Za-zА-Яа-яЁё0-9]+)*")
_STOP = {
    "лиценз", "электр", "бессро", "годова", "рабоче", "рабочи", "рабоч", "место", "мест", "одном", "одно", "один",
    "новая", "продле", "для", "версия", "верси", "защит", "постоя", "базова", "станда", "на", "год", "года", "лет",
    "месяц", "пакет", "комплек", "компле", "серт", "сертиф", "фстэк", "фсб", "редакц", "шт", "штук", "пользо",
    "устрой", "сервер", "компью", "пк", "узлов", "узла", "узел", "the", "for", "and", "with", "license", "licen",
    "edition", "users", "user", "year", "years", "код", "безопа", "доктор", "ооо", "группа",
}
_LATIN_OK = {"store5", "store", "vat", "pdf", "rub", "usd", "eur", "id", "it", "ok"}


def _norm_tok(t: str) -> str:
    t = t.lower().replace("ё", "е")
    return t if re.search(r"\d", t) or re.fullmatch(r"[a-z.\-]+", t) else t[:6]


def _toks(text: str) -> list[tuple[str, int]]:
    return [(_norm_tok(m.group(0)), m.start()) for m in _TOK_RE.finditer(text or "")]


def _card_keys(cards: list[dict]) -> list[set[str]]:
    keys = []
    for c in cards:
        k = {t for t, _ in _toks(str(c.get("name") or "")) if t not in _STOP and (len(t) >= 3 or re.search(r"\d", t))
             and not re.fullmatch(r"\d+", t)}
        if c.get("article"):
            k.add(str(c["article"]).lower())
        keys.append(k)
    if len(keys) >= 2:
        common = set.intersection(*keys)
        keys = [k - common for k in keys]
    return keys


def _strong(t: str) -> bool:
    return bool(re.fullmatch(r"[a-z][a-z.\-]{2,}", t) or (re.fullmatch(r"[а-я]+", t) and len(t) >= 6)
                or (re.search(r"[a-zа-я]", t) and re.search(r"\d", t)))


def _mentions(sent: str, cards: list[dict]) -> list[tuple[int, int]]:
    """(position, card index) of each place where the sentence names a card of the answer."""
    keys = _card_keys(cards)
    toks = _toks(sent)
    out: list[tuple[int, int]] = []
    for i, k in enumerate(keys):
        hits = [(t, pos) for t, pos in toks if t in k]
        if len({t for t, _ in hits}) >= 2 or any(_strong(t) for t, _ in hits):
            out.append((min(pos for _, pos in hits), i))
    return sorted(out)


def _owner(pos: int, ments: list[tuple[int, int]]) -> int | None:
    before = [i for p, i in ments if p < pos]
    if before:
        return before[-1]
    after = [i for p, i in ments if p > pos]
    return after[0] if after else None


def _foreign_product(sent: str, cards: list[dict]) -> bool:
    """The sentence names a product (a Latin brand word) that no card of the answer holds."""
    card_toks = {t for c in cards for t, _ in _toks(f"{c.get('name') or ''} {c.get('article') or ''}")}
    for t, _ in _toks(sent):
        if re.fullmatch(r"[a-z][a-z.\-]{2,}", t) and t not in _LATIN_OK and t not in card_toks:
            return True
    return False


def _bound_bad(sent: str, cards: list[dict]) -> bool | None:
    """True / False when the sentence names cards of the answer (the binding decides); None when it names none."""
    ments = _mentions(sent, cards)
    if not ments:
        return True if _foreign_product(sent, cards) else None
    groups = allowed_amounts(cards) if len(cards) >= 2 else set()
    group_only = groups - set().union(*(allowed_amounts([c]) for c in cards)) if groups else set()
    for m in AMOUNT_RE.finditer(sent):
        whole = re.sub(r"\D", "", m.group(1))
        v = _dec(whole + ("." + m.group(2) if m.group(2) else ""))
        if v is None:
            continue
        own = _owner(m.start(), ments)
        if own is None:
            continue
        if not (_close(v, allowed_amounts([cards[own]])) or _close(v, group_only)):
            return True
    masked = sent
    for c in cards:
        if c.get("name"):
            masked = masked.replace(str(c["name"]), " " * len(str(c["name"])))
    masked = re.sub(r"«[^»]*»", lambda x: " " * len(x.group(0)), masked)
    for m in COUNT_RE.finditer(masked):
        n = int(m.group(1) or m.group(2))
        own = _owner(m.start(), ments)
        if own is not None and n > 1 and n not in card_counts([cards[own]]):
            return True
    return False


def bad_money_sentence(sent: str, cards: list[dict], allowed: set[Decimal] | None = None,
                       counts: set[int] | None = None) -> bool:
    """True when the sentence holds an amount that no card of the answer gives, or an amount next to a count that is
    not a card's quantity."""
    vals = amounts(sent)
    if not vals or EXEMPT_RE.search(sent):
        return False
    allowed = allowed_amounts(cards) if allowed is None else allowed
    if any(not _close(v, allowed) for v in vals):
        return True
    if cards:
        bound = _bound_bad(sent, cards)
        if bound is not None:
            return bound
    counts = card_counts(cards) if counts is None else counts
    bare = re.sub(r"«[^»]*»", " ", sent)  # a count inside a product name («…, на 5 рабочих мест») is the name's
    for c in cards:
        if c.get("name"):
            bare = bare.replace(str(c["name"]), " ")
    for m in COUNT_RE.finditer(bare):
        n = int(m.group(1) or m.group(2))
        if counts and n not in counts and n > 1:
            return True
    return False


def clean_money(text: str, cards: list[dict]) -> str:
    """The text with every sentence cut whose amount or count does not come from the cards of this answer."""
    if not text or not AMOUNT_RE.search(text):
        return text
    allowed, counts = allowed_amounts(cards), card_counts(cards)
    return compose.drop_sentences(text, lambda s: bad_money_sentence(s, cards, allowed, counts), keep_if_empty=False)


def drop_card_pointers(text: str, has_cards: bool) -> str:
    """«Цена со скидкой показана в карточке» and the like only next to a card."""
    if has_cards or not text or not CARD_POINTER_RE.search(text):
        return text
    return compose.drop_sentences(text, lambda s: bool(CARD_POINTER_RE.search(s)), keep_if_empty=False)


def outlier_cards(cards: list[dict], ceiling: Decimal) -> list[str]:
    """Offer ids of cards that code never shows: a total above the ceiling, or a total more than 10 times the lowest
    total of the other cards of the same answer."""
    out: list[str] = []
    totals = {c["offer_id"]: _dec(c.get("total")) for c in cards if _dec(c.get("total")) is not None}
    for oid, t in totals.items():
        if t > ceiling:
            out.append(oid)
    rest = {o: t for o, t in totals.items() if o not in out}
    if len(rest) >= 2:
        low = min(rest.values())
        if low > 0:
            out += [o for o, t in rest.items() if t > low * RATIO_MAX]
    return out


# ---------------------------------------------------------------- wave 11, items 4 and 9: the licence term

TERM_TXT_RE = re.compile(r"(?<![\w-])(?:на|сроком(?:\s+на)?|срок(?:ом)?\s*[:—-]?)\s+(\d{1,2}|один|два|три|пять)\s+"
                         r"(месяц\w*|мес\b\.?|год\w*|лет)\b|(?<![\w-])на\s+год\b|\bгодов\w+\b|\bбессрочн\w*", re.IGNORECASE)
_TERM_NUM = {"один": 1, "два": 2, "три": 3, "пять": 5}


def stated_terms(sent: str) -> list[int]:
    """Licence terms in months that a sentence states («на 12 месяцев» → 12, «бессрочная» → 0)."""
    out = []
    for m in TERM_TXT_RE.finditer(sent or ""):
        w = m.group(0).lower()
        if "бессрочн" in w:
            out.append(0)
        elif m.group(1):
            n = int(m.group(1)) if m.group(1).isdigit() else _TERM_NUM[m.group(1).lower()]
            out.append(n if m.group(2).lower().startswith("мес") else n * 12)
        else:  # «на год», «годовая»
            out.append(12)
    return out


def term_words(months: int | None) -> str:
    if months is None:
        return "срок не указан"
    if months == 0:
        return "бессрочная"
    if months % 12 == 0:
        y = months // 12
        return f"на {y} " + ("год" if y == 1 else "года" if y in (2, 3, 4) else "лет")
    return f"на {months} " + ("месяц" if months == 1 else "месяца" if months in (2, 3, 4) else "месяцев")


def clean_terms(text: str, card_terms: list[int | None], names: dict[int | None, str] | None = None) -> str:
    """Wave 11, item 4: a statement of a licence term that no card of the answer has («на 12 месяцев» for a perpetual
    1С licence) is cut, and the term of the card is said from the offer. Questions stay."""
    if not text or not card_terms or not TERM_TXT_RE.search(text):
        return text
    have = set(card_terms)
    cut = [False]

    def bad(s: str) -> bool:
        if s.rstrip().endswith("?") and len(have) > 1:
            return False  # a question between the terms of the cards («на 1 год или на 2 года?») stays
        terms = stated_terms(s)
        if terms and any(t not in have for t in terms):
            cut[0] = True
            return True
        return False
    out = compose.drop_sentences(text, bad, keep_if_empty=False)
    if not cut[0]:
        return text
    if len(have) == 1:
        t = next(iter(have))
        line = ("Срок лицензии в карточке не указан, его подтвердит менеджер." if t is None
                else "Лицензия бессрочная." if t == 0 else f"Лицензия {term_words(t)}.")
        out = compose.compose(line, [out]) if out.strip() else line
    return out


def term_absent_line(client_term: int | None, card_terms: list[int | None], line_terms: list[int | None]) -> str | None:
    """Wave 11, item 9: the client named a term the line lacks («бессрочная KES»): the first sentence says so and
    names the terms that the catalog has."""
    if client_term is None or not card_terms or client_term in card_terms:
        return None
    known = sorted({t for t in line_terms if t is not None})
    if client_term in known:
        return None
    what = "Бессрочной лицензии" if client_term == 0 else f"Лицензии {term_words(client_term)}"
    if not known:
        return f"{what} у этой линейки в каталоге нет."
    alts = [term_words(t) for t in known if t != 0][:4]
    if 0 in known:
        alts = ["бессрочная"] + alts
    tail = ", ".join(alts[:-1]) + (" и " if len(alts) > 1 else "") + alts[-1] if alts else ""
    tail = re.sub(r"\bна (\d)", r"\1", tail).replace(" и на ", " и ")
    return f"{what} у этой линейки в каталоге нет, есть {('на ' + tail) if not tail.startswith('бессроч') else tail}."
