"""Repair in code of the checker failures that have a safe mechanical fix, so no second model call is needed.

`repair(answer, errors, seen, picks)` returns a fixed copy of the answer or None. The loop then runs the checker
again on the fixed answer and takes it only when that check passes, so a repair never lets an unchecked fact
through. Fixes, each in the safe direction (less text, never new facts):
- a card id or a source id that no tool returned: drop the id; a button with an unseen name: drop the button;
- a source id written in the text: delete the id token;
- a money amount or a number next to a price word that equals the price or the total of the ONE offer shown as a
  card: replace it with the server placeholder {{price:ID}} / {{total:ID}};
- an unseen product name, article, version or year, or any other money amount in a sentence that is not the only
  content: delete that sentence (a question or a «нет» sentence stays: it may be the point of the answer).
"""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

from app.agent.checker import MONEY_RE, NOT_SENTENCE_ERR, PH_RE, PRICE_NUM_RE, SENT_RE, SOURCE_ID_RE, STRONG_NEG_RE

CARD_ERR = re.compile(r"^cards: id «([^»]+)» не приходил")
SOURCE_ERR = re.compile(r"^sources: id «([^»]+)» не приходил")
TEXT_SRC_ERR = re.compile(r"^text: id источника в тексте")
QR_ERR = re.compile(r"^quick_replies: (?:название «([^»]+)» не найдено|«([^»]+)» похоже на артикул|версия или год «([^»]+)»)")
# errors whose sentence may be deleted: «text: …» with the offending fragment in «…»
SENT_ERRS = [re.compile(p) for p in (
    r"^text: название «([^»]+)» не найдено",
    r"^text: «([^»]+)» похоже на артикул или код",
    r"^text: артикул «([^»]+)» в тексте",
    r"^text: версия или год «([^»]+)» не из результатов",
    r"^text: похоже на сумму денег «([^»]+)»",
    r"^text: число «([^»]+)» (?:рядом со словом о цене|не из результатов)",
    r"^text: сумма словами «([^»]+)»",
    r"^text: скидка «([^»]+)»",   # the client's own percent repeated: the server writes the terms lines itself
)]
MONEY_ERR = re.compile(r"^text: (?:похоже на сумму денег|число) «([^»]+)»")


def _num(s: str) -> Decimal | None:
    digits = re.sub(r"[^\d,.]", "", s).replace(",", ".")
    digits = re.sub(r"\.(?=\d{3}(?:\D|$))", "", digits) if digits.count(".") > 1 else digits
    try:
        return Decimal(digits) if digits else None
    except InvalidOperation:
        return None


def _placeholder(frag: str, cards: list[str], picks: dict, prices: dict[str, Decimal]) -> str | None:
    """{{total:ID}} or {{price:ID}} when the money fragment equals the total or the price of the one shown card."""
    if len(cards) != 1:
        return None
    oid = cards[0]
    v = _num(frag)
    if v is None:
        return None
    p = picks.get(oid) or {}
    try:
        if p.get("total") not in (None, "") and Decimal(str(p["total"])) == v:
            return f"{{{{total:{oid}}}}}"
    except InvalidOperation:
        pass
    if prices.get(oid) is not None and prices[oid] == v:
        return f"{{{{price:{oid}}}}}"
    return None


def card_sentences(cards: list[str], picks: dict) -> str:
    """One sentence per shown card (up to 3): name, quantity, unit price and total, all as server placeholders."""
    out = []
    for oid in cards[:3]:
        p = picks.get(oid) or {}
        if p.get("total") not in (None, ""):
            if p.get("unit") == "per_pack" and p.get("covers"):
                out.append(f"Позиция {{{{name:{oid}}}}} (пакет на {{{{covers:{oid}}}}}) стоит {{{{total:{oid}}}}}.")
            else:
                out.append(f"Позиция {{{{name:{oid}}}}} на {{{{qty:{oid}}}}} шт. стоит {{{{price:{oid}}}}} за штуку, "
                           f"итого {{{{total:{oid}}}}}.")
        else:
            out.append(f"Позиция {{{{name:{oid}}}}} стоит {{{{price:{oid}}}}} за штуку.")
    return " ".join(out)


def repair(answer: dict, errors: list[str], picks: dict | None = None,
           prices: dict[str, Decimal] | None = None) -> dict | None:
    """A fixed copy of the checked answer, or None when an error has no safe fix."""
    if not answer or not errors:
        return None
    out = dict(answer)
    text = out.get("text") or ""
    cards = list(out.get("cards") or [])
    sources = list(out.get("sources") or [])
    qrs = list(out.get("quick_replies") or [])
    picks, prices = picks or {}, prices or {}
    drop_frags: list[str] = []
    not_sentence = NOT_SENTENCE_ERR in errors
    for e in errors:
        if e == NOT_SENTENCE_ERR:
            continue
        m = CARD_ERR.match(e)
        if m:
            cards = [c for c in cards if c != m.group(1)]
            continue
        m = SOURCE_ERR.match(e)
        if m:
            sources = [s for s in sources if s != m.group(1)]
            continue
        m = QR_ERR.match(e)
        if m:
            frag = next(x for x in m.groups() if x)
            qrs = [q for q in qrs if frag not in q]
            continue
        if TEXT_SRC_ERR.match(e):
            text = SOURCE_ID_RE.sub("", text)
            text = re.sub(r"\(\s*\)|«\s*»", "", text)
            continue
        m = MONEY_ERR.match(e)
        if m and m.group(1) in text:
            ph = _placeholder(m.group(1), cards, picks, prices)
            if ph:
                frag = m.group(1)
                # the money fragment with its currency word: «12 500 ₽» → «{{total:ID}}»
                cur = re.compile(re.escape(frag) + r"(?:\s*(?:₽|руб\w*|р\.))?", re.IGNORECASE)
                text = cur.sub(ph, text, count=1)
                continue
        m = next((rx.match(e) for rx in SENT_ERRS if rx.match(e)), None)
        if m:
            drop_frags.append(m.group(1))
            continue
        return None  # an error kind with no safe fix: the model writes the answer again
    if not_sentence:
        # a bare amount («135 765 ₽»): the whole text is rebuilt from the shown cards, numbers as server placeholders
        built = card_sentences(cards, picks)
        if not built:
            return None
        out.update({"text": built, "cards": cards, "sources": sources, "quick_replies": qrs})
        return out
    if drop_frags:
        from app.agent.compose import split as _split  # noqa: PLC0415  (URLs, e-mails and «Dr.Web» stay whole)
        sents = [x.text + " " for x in _split(text)]
        bad = [s for s in sents if any(f in s or f in PH_RE.sub(" ", s) for f in drop_frags)]
        if not bad:
            return None
        for s in bad:
            if "?" in s or STRONG_NEG_RE.search(s):
                return None  # a question or a «нет» sentence is the point of the answer: not ours to cut
        kept = [s for s in sents if s not in bad]
        rest = "".join(kept).strip()
        if len(re.findall(r"\w+", PH_RE.sub("", rest))) < 4 or not (cards or "?" in rest or len(kept) >= 2):
            return None
        text = rest
    text = re.sub(r"[ \t]{2,}", " ", text).strip()
    if not text:
        return None
    out.update({"text": text, "cards": cards, "sources": sources, "quick_replies": qrs})
    return out


# re-exported for the loop's tests
__all__ = ["repair", "MONEY_RE", "PRICE_NUM_RE"]
