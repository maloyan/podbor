"""Wave 17 (R06 item 1): a question about a property of a named product («есть ли русский язык в Office 2024 для дома
и бизнеса?») is answered by code from the offer's own name and feed params first. Only when the name and the params
do not hold the property does the model answer (product page, then «в карточке этого нет»).

Properties: language, platform, term, delivery, licence kind. The answer quotes the card value and names the card."""
from __future__ import annotations

import re
from typing import Any

from app.agent.ports import as_dict
from app.agent.tools import g

LANG_Q = re.compile(r"(?:русск\w*|английск\w*)\s+(?:язык|верси|интерфейс)\w*|язык\w*\s+интерфейс\w*|"
                    r"\bна\s+русском\b|русифик\w*|\bязык\w*\b", re.IGNORECASE)
PLAT_WORD = re.compile(r"\b(?:на|под|для|с)\s+(mac\s*os|macos|mac|мак\w*|linux|линукс\w*|windows|виндовс\w*|"
                       r"android|андроид\w*|ios)\b", re.IGNORECASE)
PLAT_VERB = re.compile(r"\b(?:работа\w*|пойд[её]т|запуст\w*|поддерж\w*|совместим\w*|подойд[её]т|став\w*)", re.IGNORECASE)
PLAT_Q = re.compile(r"\bплатформ\w*\b", re.IGNORECASE)
DELIV_Q = re.compile(r"электронн\w*|коробк\w*|\bbox\b|носител\w*|\bдиск\w*|способ\w*\s+(?:доставки|поставки)|"
                     r"как\s+(?:поставляется|приходит|доставля\w*)", re.IGNORECASE)
TERM_Q = re.compile(r"бессрочн\w*|подписк\w*|срок\w*\s+действ\w*|на\s+какой\s+срок|на\s+сколько\s+(?:лет|месяц)",
                    re.IGNORECASE)
KIND_Q = re.compile(r"продлени\w*\s+или\s+нов\w*|нов\w*\s+или\s+продлени\w*|это\s+продлени\w*", re.IGNORECASE)
ASK_RE = re.compile(r"\?|\bесть\s+ли\b|\bли\b|подскаж|уточн", re.IGNORECASE)
BLOCK_RE = re.compile(r"сколько\s+стоит|стоимост|почём|почем|\bцен[аыуе]\b|скидк|счёт|счет\b|\bкп\b|"
                      r"куп(?:ить|лю)|оформ|аналог", re.IGNORECASE)
STRIP_RE = re.compile("|".join(p.pattern for p in (LANG_Q, PLAT_Q, PLAT_WORD, PLAT_VERB, DELIV_Q, TERM_Q, KIND_Q)) +
                      r"|\bесть\s+ли\b|\bли\b|\bв\b|\bэто\b|\bподскажите\b|\bа\b|\bесть\b|\bкаком\s+виде\b",
                      re.IGNORECASE)

PLAT_WORDS = {"mac": "macOS", "мак": "macOS", "linux": "Linux", "линукс": "Linux", "windows": "Windows",
              "виндовс": "Windows", "android": "Android", "андроид": "Android", "ios": "iOS"}


def asked_kind(text: str) -> str | None:
    t = text or ""
    if not ASK_RE.search(t) or BLOCK_RE.search(t) or len(t) > 220 or t.count("?") > 1:
        return None
    if LANG_Q.search(t):
        return "lang"
    if PLAT_Q.search(t) or (PLAT_WORD.search(t) and PLAT_VERB.search(t)):
        return "platform"
    for kind, rx in (("delivery", DELIV_Q), ("kind", KIND_Q), ("term", TERM_Q)):
        if rx.search(t):
            return kind
    return None


def _params(o: Any) -> dict:
    p = g(o, "params", default={}) or {}
    return p if isinstance(p, dict) else {}


def _pval(o: Any, *keys: str) -> str | None:
    p = _params(o)
    for k in keys:
        vals = [str(v) for v in (p.get(k) or []) if str(v).strip() and not re.match(r"друг|не опред", str(v), re.I)]
        if vals:
            return ", ".join(vals)
    return None


def fact(o: Any, kind: str) -> str | None:
    """The card's own value of the property, or None (the name and the feed params do not hold it)."""
    name = str(g(o, "display_name", "name", default="") or "")
    desc = str(g(o, "description", default="") or "")
    if kind == "lang":
        v = _pval(o, "Язык интерфейса", "Язык")
        if v:
            return f"язык интерфейса: {v.lower()}"
        m = re.search(r"Язык интерфейса:\s*([^•\n]+)", desc)
        if m:
            return f"язык интерфейса: {m.group(1).strip().lower()}"
        if re.search(r"russian\s+edition|русск\w*\s+(?:верси|редакци)|\brus\b", name, re.I):
            return "русская версия (в названии)"
        return None
    if kind == "platform":
        plats = g(o, "platforms", default=None) or []
        if isinstance(plats, str):
            plats = [plats]
        v = _pval(o, "Платформа", "Совместимая архитектура/платформа", "Операционная система")
        if plats:
            return "платформа: " + ", ".join(str(x) for x in plats)
        return f"платформа: {v}" if v else None
    if kind == "delivery":
        d = str(g(o, "delivery", default="") or "")
        v = _pval(o, "Тип поставки", "Способ доставки")
        if d == "electronic" or (v and re.search(r"электрон", v, re.I)):
            return "поставка электронная"
        if d in ("box", "physical") or (v and re.search(r"короб|физич|носит", v, re.I)):
            return "поставка на физическом носителе (коробка)"
        return None
    if kind == "term":
        if re.search(r"бессрочн", name, re.I):
            return "лицензия бессрочная"
        m = re.search(r"на\s+(\d+)\s+(год|года|лет|месяц\w*)", name, re.I)
        if m:
            return f"срок: {m.group(1)} {m.group(2)}"
        tm = g(o, "term_months", default=None)
        if tm not in (None, "", 0, "0"):
            return f"срок: {tm} мес."
        return None
    if kind == "kind":
        lk = str(g(o, "license_kind", default="") or "")
        return {"new": "новая лицензия", "renewal": "продление"}.get(lk)
    return None


def _yes_no(kind: str, text: str, value: str) -> str | None:
    """«Да» / «Нет» when the client asked about one value and the card value settles it."""
    low = text.lower()
    if kind == "lang" and re.search(r"русск|на\s+русском|русифик", low):
        return "Да" if re.search(r"русск", value) else None
    if kind == "platform":
        want = asked_platform(text)
        if want and want.lower() in value.lower():
            return "Да"
        return None  # a platform missing from the card list is said as «не указан», never as a bare «нет»
    if kind == "delivery" and re.search(r"электрон", low):
        return "Да" if "электрон" in value else "Нет"
    if kind == "term" and re.search(r"бессрочн", low):
        return "Да" if "бессрочн" in value else "Нет"
    return None


def asked_platform(text: str) -> str | None:
    m = PLAT_WORD.search(text or "")
    word = (m.group(1) or "").lower() if m else ""
    return next((v for k, v in PLAT_WORDS.items() if word.startswith(k)), None)


def product_offers(catalog: Any, text: str) -> tuple[str, list[dict]]:
    """(line title, offers) of the one line the client named (strict: the title holds the client's product words)."""
    query = " ".join(STRIP_RE.sub(" ", text or "").split()).strip(" ,.?!")
    if len(query) < 3:
        return "", []
    try:
        pw = catalog.product_words(query) or query
        hits = catalog.search_lines(pw, limit=3)
    except Exception:  # noqa: BLE001
        return "", []
    if not hits:
        return "", []
    h = hits[0]
    from app.catalog.search import query_tokens  # noqa: PLC0415

    title = str(getattr(h, "title", "") or "")
    toks = [t for t in query_tokens(pw) if len(t) >= 2]
    if not toks or not all(t[:5] in title.lower() for t in toks):
        # wave 18 (j17-100903): a greeting or intent words around the name («добрый день! хотим приобрести лицензию
        # office 2024 для дома и бизнеса»): the line whose whole title (the vendor word may be left out) is in the
        # client's text, with a Latin word or a number in it; else the model answers
        qset = {t[:5] for t in toks}
        h = next((x for x in hits if _title_in_query(str(getattr(x, "title", "") or ""), qset)), None)
        if h is None:
            return "", []
        title = str(getattr(h, "title", "") or "")
    offers = [as_dict(o) for o in (catalog.line_offers(h.line_id) or [])]
    return title, offers


def _title_in_query(title: str, qset: set[str]) -> bool:
    from app.catalog.search import query_tokens  # noqa: PLC0415

    tt = [t for t in query_tokens(title) if len(t) >= 2]
    if tt and tt[0][:5] not in qset:
        tt = tt[1:]  # the vendor word («Microsoft») is often left out by the client
    hard = [t for t in tt if re.search(r"[a-z0-9]", t)]
    return len(tt) >= 2 and bool(hard) and all(t[:5] in qset for t in tt)


def answer(catalog: Any, text: str) -> dict | None:
    """{"text", "offer_id", "name", "value"} from the card, or None."""
    kind = asked_kind(text)
    if kind is None:
        return None
    title, offers = product_offers(catalog, text)
    if not offers:
        return None
    vals = [(o, fact(o, kind)) for o in offers]
    known = [(o, v) for o, v in vals if v]
    if not known or len({v for _, v in known}) != 1 or len(known) < len(vals):
        return None  # the offers disagree or some say nothing: the model reads the page
    o, value = sorted(known, key=lambda x: (g(x[0], "price", default=None) in (None, "", 0, "0"),
                                            str(g(x[0], "id", "offer_id"))))[0]
    oid = str(g(o, "id", "offer_id"))
    name = str(g(o, "display_name", "name", default=oid)) if len(offers) == 1 else title
    yn = _yes_no(kind, text, value)
    # wave 18 (j17-100903): never «в карточке»: the answer has no card, and the checker rejects a card reference
    # with no card (the turn then went to the model, which said «не указан»)
    where = f"в описании товара «{name}»" if len(offers) == 1 else f"в описаниях товаров «{name}» ({len(offers)} позиций)"
    body = f"{where} указано: {value}."
    want = asked_platform(text) if kind == "platform" else None
    if want and not yn:
        body += f" {want} там не указан."
    text_out = f"{yn}, {body}" if yn else body[0].upper() + body[1:]
    return {"text": text_out, "offer_id": oid, "name": name, "value": value, "kind": kind}
