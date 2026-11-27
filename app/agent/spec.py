"""Specification check: a pasted list of positions, checked row by row against the catalog by code. No model.

Evidence: 70 of the 495 real client requests are of the class «Конфигурация / спецификация» (43 hold an article),
and the shop's own «Запрос цены» form takes a file with a list.

Path of one list:
1. detect(text): 2+ lines (or «;»-separated items, or a table pasted from Excel with tabs) where 2+ items hold an
   article-like token or a quantity («- 50 шт», «x10», «2 лицензии», «на 25 пользователей»). Up to MAX_ROWS rows;
   the rows above it are returned as overflow (the manager gets them). Free text around the list is kept.
2. parse_row(line): article, name, quantity, the unit word, term and licence kind words.
3. resolve_row(catalog, row): catalog.lookup for the article (exact, then the strict one-typo fuzzy), else a line
   search by the name with the strict fit (every client word starts a title word); the offer by pick_offer with a
   new licence and 1 year by default; the price by price_offer with the row's own unit word. Exactly one status:
   exact | check | needs_unit | no_price | not_found.
4. answer_text + table(rows): the short text and ONE table card `spec_table`. All money is Decimal, by code.

The state lives in the dialog slot `spec`: simple edits (add a row, remove row N, change the quantity of row N, an
answer to the open question of a «проверьте» row) are applied by code on the next turns.
"""
from __future__ import annotations

import os
import re
from decimal import Decimal, InvalidOperation
from typing import Any

from app.agent.pii import mask_pii
from app.agent.ports import as_dict

MAX_ROWS = 40
CLIENT_CHARS = 60
MODEL_FREE_CHARS = 1500  # the free text around a list that the model may see (wave 12, item 7)
STATUSES = ("exact", "check", "needs_unit", "no_price", "not_found", "unparsed")
# «unparsed» (wave 11, item 8): a line of the list that the parser could not read as a product row. Rows in = rows out:
# it stays in the table with this status and goes to the manager, never vanishes.
STATUS_LABELS = {"exact": "точно", "check": "проверьте", "needs_unit": "уточните единицу",
                 "no_price": "цена по запросу", "not_found": "нет в каталоге", "unparsed": "не разобрано"}
KP_BUTTON = "Сделать КП на точные позиции"
CLARIFY_BUTTON = "Уточнить позиции «проверьте»"
MANAGER_BUTTON = "Позвать оператора"  # app/agent/policy.py OPERATOR_BUTTON: the widget calls the operator at once

# ---------------------------------------------------------------- parsing

ARTICLE_RE = re.compile(r"(?<![\w*+.\[\]-])(?=[\w*+.\[\]-]*\d)(?=[\w*+.\[\]-]*[A-Za-z])[A-Za-z0-9][A-Za-z0-9_*+.\[\]-]{5,}"
                        r"(?<![.\-_])(?![\w*+\[\]-])")
# wave 14 (batch 2 A): a whitespace token that holds a digit, Latin letters and Cyrillic LOOK-ALIKE letters only is an
# article typed with the wrong script («ASCON_ОО-0069788»: the feed itself holds the Cyrillic «О»); one script before
# the article match, as the single lookup does
_LOOK_CYR = "АВЕКМНОРСТУХавекмнорстух"
_LOOK_LAT = "ABEKMHOPCTYXabekmhopctyx"
_LOOK_TABLE = str.maketrans(_LOOK_CYR, _LOOK_LAT)
_TOKEN_RE = re.compile(r"\S+")
# an article with no digit: Latin groups joined by dashes («INT-RRS-PL»); looked up in the catalog before the name
LETTER_CODE_RE = re.compile(r"(?<![\w-])[A-Z][A-Z0-9]{1,}(?:-[A-Z0-9]{1,}){1,}(?![\w-])")


def _latin_articles(text: str) -> str:
    """Articles typed with look-alike Cyrillic letters get Latin letters («KL4863RАQFS», «ASCON_ОО-0069788»)."""
    def one(m: re.Match) -> str:
        t = m.group(0)
        if not re.search(r"[А-Яа-яЁё]", t) or not re.search(r"\d", t) or not re.search(r"[A-Za-z]", t):
            return t  # only a token that already mixes the scripts and holds a digit
        core = t.translate(_LOOK_TABLE)
        if re.search(r"[А-Яа-яЁё]", core) or not re.search(r"[A-Za-z]", core):
            return t  # a real Russian word with a number («Компас-3D»): untouched
        return core
    return _TOKEN_RE.sub(one, text or "")
ID_STORE_RE = re.compile(r"\b(?:ID\s*Store|ID|арт(?:икул)?\.?)\s*[:№#]?\s*(\d{4,7})\b", re.IGNORECASE)
ARTICLE_WORD_RE = re.compile(r"\b(?:артикул\w*|арт\.|код\s+товара|sku|part\s*number|p/n)\s*[:№#]?\s*", re.IGNORECASE)
UNIT_WORDS = (r"шт\b\.?|штук\w*|лицензи\w*|лиц\.|пользовател\w*|польз\.|юзер\w*|users?\b|пк\b|компьютер\w*|узл\w*|узел\b|"
              r"nodes?\b|устройств\w*|devices?\b|рабоч\w*\s+мест\w*|рабоч\w*\s+станц\w*|мест\w*\b|почтов\w*\s+ящик\w*|"
              r"ящик\w*|mailbox\w*|администратор\w*|оператор\w*|сервер\w*|servers?\b|ядр\w*|ядер\b|cores?\b|сесси\w*|"
              r"подключени\w*|копи\w*|pcs\b|ключ\w*|сотрудник\w*|экз\.?|комплект\w*|пакет\w*")
QTY_UNIT_RE = re.compile(rf"(?<![\w.,/-])(\d{{1,5}})\s*({UNIT_WORDS})", re.IGNORECASE)
CART_UNIT_RE = re.compile(r"шт|штук|экз|комплект|пакет|копи|pcs", re.IGNORECASE)
QTY_X_RE = re.compile(r"(?:(?<=\s)|^)[xх×*]\s*(\d{1,5})(?![\w.,])|(?<![\w.,/-])(\d{1,5})\s*[xх×](?=\s|$)(?!\s*\d)", re.IGNORECASE)
QTY_WORD_RE = re.compile(r"(?:кол-?во|количеств\w*|qty)\s*[:=-]?\s*(\d{1,5})", re.IGNORECASE)
QTY_TAIL_RE = re.compile(r"(?:[-–—:|,=]|\s)\s*(\d{1,5})\s*\.?\s*$")
TERM_Y_RE = re.compile(r"\b(?:на|сроком\s+на)?\s*(\d{1,2}|один|два|три|пять)\s*[- ]?(?:х\s+)?(год|года|лет)\b", re.IGNORECASE)
TERM_ONE_RE = re.compile(r"\b(?:на|сроком\s+на)\s+год\b|\bгодов\w+", re.IGNORECASE)
TERM_M_RE = re.compile(r"\b(?:на\s+)?(\d{1,2})\s*(?:мес\w*|month\w*|m)\b\.?", re.IGNORECASE)
PERP_RE = re.compile(r"бессрочн\w*|perpetual|постоянн\w*\s+защит\w*", re.IGNORECASE)  # «постоянная защита» = perpetual (feed: «постоянная защита, бессрочная»)
RENEW_RE = re.compile(r"продлени\w*|продлить|renewal|\bпродл\.", re.IGNORECASE)
ACADEMIC_RE = re.compile(r"академ\w*|образоват\w*|edu\b", re.IGNORECASE)
BULLET_RE = re.compile(r"^\s*(?:№\s*\d{1,3}[.)]?|\d{1,3}\s*[.)]|[-–—•*·]+)\s*")
HEADER_RE = re.compile(r"^(?:артикул|наименование|название|кол-?во|количество|цена|сумма|№|n|позиция|товар)\b", re.I)
WORD_NUMS = {"один": 1, "два": 2, "три": 3, "пять": 5}
# words of a client row that do not name the product (the strict fit ignores them)
GENERIC = {"лицензия", "лицензии", "лицензий", "лицензию", "лицензиями", "базовая", "базовой", "электронная",
           "электронный", "ключ", "ключа", "ключи", "подписка", "подписки", "подписку", "версия", "версии", "редакция",
           "редакции", "новая", "новой", "новые", "продление", "продления", "для", "бизнеса", "на", "по", "и", "с",
           "шт", "штук", "год", "года", "лет", "месяцев", "мес", "коммерческая", "коммерческой", "box", "esd", "oem",
           "бессрочная", "бессрочной", "бессрочную", "бессрочный", "годовая", "годовую", "годовой", "perpetual",
           # wave 12, item B (record 101699): the class word and the unit phrase «на одном рабочем месте»
           "скзи", "право", "использования", "одном", "одно", "рабочем", "месте", "постоянная", "постоянной"}
# short forms of a list row that the feed spells out («РС» = рабочая станция)
ROW_ABBR = [(re.compile(r"(?<![\w])(?:рс|арм)(?![\w])", re.I), "рабочая станция"),
            (re.compile(r"(?<![\w])(?:сс|срв)(?![\w])", re.I), "сервер")]
# an offer for a private person or for home use: never in a row of an organisation's list (batch 2, C)
HOME_RE = re.compile(r"для\s+дома(?!\s+и\s+бизнеса)|\bhome\b(?!\s*(?:&|and)\s*business)|домашн\w*|"
                     r"для\s+физическ(?!\w*\s+(?:сервер|машин|хост|узл|устройств|диск))\w*|физическ\w+\s+лиц|персональн\w*|для\s+семьи|\bpersonal\b|\bfamily\b|"
                     r"для\s+учеб\w*\s+и\s+дома|для\s+дома\s+и\s+учеб\w*", re.IGNORECASE)
# a bare ID Store number that opens a list row and is followed by a count (wave 11, item 8: «240281 1 шт»); never a year
BARE_ID_RE = re.compile(r"^\s*(?!(?:19|20)\d\d\b)(\d{4,7})(?=\s*(?:[-–—:x×х]\s*)?\d{1,5}\s*(?:шт|штук|лиц|экз|pcs)?\.?\s*$)",
                        re.IGNORECASE)
# the tender wording around a product name (record 100782): «право на использование программы для ЭВМ …
# (основной модуль)» is not the product name
RIGHTS_RE = re.compile(r"(?:неисключительн\w+\s+)?прав\w*\s+на\s+использовани\w*(?:\s+программ\w*(?:\s+для\s+эвм)?)?|"
                       r"\bна\s+право\s+использовани\w*|"
                       r"\(?\s*основн\w*\s+модул\w*\s*\)?|программ\w*\s+для\s+эвм", re.IGNORECASE)
# «КП на:», «нужно КП на 2 продукта», «прошу КП на следующие позиции»: the lines after it are rows even with no count
KP_LIST_RE = re.compile(r"\bкп\s+на\s*(?::|\d+\s+(?:продукт|позици|наименовани)|следующ|эти|список)|"
                        r"коммерческ\w+\s+предложени\w+\s+на\s*(?::|следующ)", re.IGNORECASE)
FREE_LINE_RE = re.compile(r"здравств|добр\w+\s+(?:день|утро|вечер)|спасиб|пожалуйст|прошу|подскаж|сообщ|"
                          r"\bнужн\w*\s+кп|\bкп\b|итого|оплат|доставк|срок\s+постав|с\s+уважени|"
                          r"\bдо\s+\d|\?\s*$|:\s*$", re.IGNORECASE)
# wave 12, item 7: an HTML tag in a row, a money amount of the client, a pack size next to a cart count
TAG_RE = re.compile(r"<\s*/?\s*[A-Za-z][^<>]{0,300}>")
MONEY_RE = re.compile(r"(?:\bпо\s+цене\s+|\bцена\s*[:=]?\s*)?(?<![\w.,])\d{1,3}(?:[ \u00a0]?\d{3})*(?:[.,]\d{1,2})?\s*"
                      r"(?:₽|руб\b\.?|рубл\w*|р\.(?!\w)|р\b|rub\b)", re.IGNORECASE)
PRICE_IGNORED_NOTE = "цена в сообщении игнорируется: цена только из каталога"
SEAT_RE = re.compile(r"(?:\bна|\bдля)\s+(\d{1,5})\s*(пк\b|компьютер\w*|пользовател\w*|устройств\w*|узл\w*|"
                     r"рабоч\w*\s+мест\w*|users?\b)", re.IGNORECASE)
PROMO_RE = re.compile(r"\bакци\w*|\bpromo\w*", re.IGNORECASE)
CART_QTY_RE = re.compile(r"(?<![\w.,/-])(\d{1,4})\s*(?:шт\b\.?|штук\w*|экз\b\.?|комплект\w*)", re.IGNORECASE)
PRIVATE_LIST_RE = re.compile(r"физ\.?\s*лиц|физлиц|частн\w+\s+лиц|для\s+себя|домашн\w+\s+(?:пк|компьютер)", re.I)


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip(" \t,;:–—-|.")


def _term(text: str) -> int | None:
    if PERP_RE.search(text):
        return 0
    m = TERM_Y_RE.search(text)
    if m:
        n = m.group(1).lower()
        v = int(n) if n.isdigit() else WORD_NUMS.get(n, 0)
        if 0 < v <= 5:
            return 12 * v
    m = TERM_M_RE.search(text)
    if m and 0 < int(m.group(1)) <= 60:
        return int(m.group(1))
    if TERM_ONE_RE.search(text):
        return 12
    return None


def _strip_terms(text: str) -> str:
    for rx in (TERM_Y_RE, TERM_M_RE, TERM_ONE_RE):
        text = rx.sub(" ", text)
    return text


def _articles(text: str) -> list[str]:
    out = []
    m = ID_STORE_RE.search(text)
    if m and re.search(r"id\s*store|\bid\b", m.group(0), re.I):
        out.append(f"ID Store {m.group(1)}")
    for m in ARTICLE_RE.finditer(re.sub(r"https?://\S+", " ", text)):
        tok = m.group(0)
        if re.fullmatch(r"\d+-[A-Za-z]+|\d+[A-Za-z]{1,3}", tok) or re.fullmatch(r"[A-Za-z]+\d{1,4}", tok):
            continue  # «12M», «Office2021», «x64»: not an article of the feed
        out.append(tok)
    return out


def _qty(text: str) -> tuple[int | None, str | None, tuple[int, int] | None]:
    """(quantity, unit word, span) of one row text with the articles and terms removed."""
    for rx in (QTY_UNIT_RE, QTY_WORD_RE, QTY_X_RE):
        m = rx.search(text)
        if m:
            num = next(x for x in m.groups() if x and x.isdigit())
            unit = m.group(2) if rx is QTY_UNIT_RE else None
            v = int(num)
            if 0 < v < 100000:
                return v, (unit.strip().lower() if unit else None), m.span()
    m = QTY_TAIL_RE.search(text)
    sep = bool(m and re.search(r"[-–—:|,=]\s*\d{1,5}\s*\.?\s*$", text))
    if m and (sep or not re.search(r"(?:windows|office|server|сервер|версия|version|v)\s*$", text[:m.start()].strip(), re.I)):
        v = int(m.group(1))
        prev = text[:m.start()].strip()
        # «Server 2022 Standard - 4»: a separator before the number; «Office 2021»: a version year, no separator
        if 0 < v < 100000 and (re.search(r"[-–—:|,=]\s*\d{1,5}\s*\.?\s*$", text) or not re.fullmatch(r"(19|20)\d\d", m.group(1))):
            if prev:
                return v, None, m.span()
    return None, None, None


def _pack_count(text: str) -> tuple[int, int, str, str] | None:
    """«на 3 ПК … 2 шт»: (pack seats, count of packs, seat unit word, text without both). A seat count after «на» /
    «для» next to a cart count (шт, штук, экз, комплект) is the pack size of the offer, the cart count is the
    quantity (wave 12, item 3: «Dr.Web Security Space на 3 ПК 1 год 2 шт» = the 3-PC licence × 2)."""
    seat = SEAT_RE.search(text)
    if not seat:
        return None
    rest = text[:seat.start()] + " " + text[seat.end():]
    cart = CART_QTY_RE.search(rest)
    if not cart:
        return None
    n, m = int(seat.group(1)), int(cart.group(1))
    if not (0 < n < 100000 and 0 < m < 10000):
        return None
    return n, m, seat.group(2).lower(), rest[:cart.start()] + " " + rest[cart.end():]


def _strip_money(text: str) -> str:
    """A money amount of the client («10 ₽», «по цене 10 руб», «10 000,00 ₽») is never a version or a count."""
    return MONEY_RE.sub(" ", text)


def model_text(text: str) -> str:
    """The free text around a pasted list as the model may see it: at most MODEL_FREE_CHARS characters (wave 12,
    item 7: a 12,000-character specification goes through the code path only)."""
    t = " ".join(str(text or "").split())
    return t if len(t) <= MODEL_FREE_CHARS else t[:MODEL_FREE_CHARS].rstrip() + "…"


def cap_for_model(text: str) -> str:
    """A message over MAX_MESSAGE_CHARS reached the turn only as a list; when the list path did not answer it, the
    model sees the first MODEL_FREE_CHARS characters, never the full 12,000."""
    if len(text or "") <= int(os.getenv("MAX_MESSAGE_CHARS", "2000")):
        return text
    return model_text(text)


def message_limit(text: str) -> int:
    """The size limit of one chat message: SPEC_MESSAGE_CHARS for a message that the specification detector accepts
    (a pasted list of up to 40 named rows), else MAX_MESSAGE_CHARS (2,000)."""
    base = int(os.getenv("MAX_MESSAGE_CHARS", "2000"))
    big = int(os.getenv("SPEC_MESSAGE_CHARS", "12000"))
    if len(text or "") <= base or len(text) > big:
        return base
    try:
        d = detect(text)
    except Exception:  # noqa: BLE001  the size gate never fails on a parse error
        return base
    return big if d and len(d.get("items") or []) >= 2 else base


def parse_row(line: str) -> dict:
    """One row of the client's list: {raw, article, name, quantity, unit_word, term_months, license_kind, org_type}
    (+ pack, pack_count for «на 3 ПК … 2 шт»)."""
    # «Нужно КП на список: 1) Kaspersky …»: the lead-in before the first list number is not the product name
    line = re.sub(r"^[^:\n]{0,80}:\s*(?=(?:№\s*)?\d{1,3}\s*[.)]\s)", "", line or "")
    raw = mask_pii(" ".join((line or "").split()))
    # HTML tags never reach the match (wave 12, item 7: «<b onmouseover…>Dr.Web Security Space</b>» was «нет в
    # каталоге»); the raw text keeps them, the widget shows it escaped
    line = _latin_articles(TAG_RE.sub(" ", line))
    cells = [c.strip() for c in (line or "").split("\t")]
    body = BULLET_RE.sub("", (line or "").strip()) if len(cells) <= 1 else ""
    qty = unit = None
    if len([c for c in cells if c]) >= 2:  # a table row pasted from Excel: one cell per field
        cells = [c for c in cells if c]
        nums = [c for c in cells if re.fullmatch(r"\d{1,5}(?:[.,]0+)?\s*(?:шт\.?)?", c, re.I)]
        if nums:
            qty = int(re.match(r"\d+", nums[-1]).group(0))
            cells.remove(nums[-1])
        cells = [c for c in cells if not re.fullmatch(r"\d{1,3}[.)]?", c)]  # a row number column
        arts = [a for c in cells for a in _articles(c) if a == c.strip() or a.startswith("ID Store")]
        article = arts[0] if arts else None
        rest = [c for c in cells if c.strip() != article and not (article and c.strip() == article)]
        # a money cell (price or sum of the client's own table) is not the name
        rest = [c for c in rest if not re.fullmatch(r"[\d\s]+(?:[.,]\d{1,2})?\s*(?:₽|руб\.?|р\.)?", c)]
        body = max(rest, key=len) if rest else ""
        text_for_slots = " ".join(cells)
    else:
        # wave 13, item 9: «…50 шт, 10 ₽, не сверять»: a price of the client and an order not to check are no part of
        # the name; the row keeps the fact, the table says that the price is the catalog's
        price_ignored = bool(MONEY_RE.search(body))
        body = _strip_money(body)
        if price_ignored:
            body = _clean(re.sub(r"[,;]?\s*(?:не\s+сверя\w*|без\s+сверк\w*|не\s+провер\w*)", " ", body, flags=re.I))
        arts = _articles(body)
        article = arts[0] if arts else None
        if article is None:
            m_id = BARE_ID_RE.match(body)
            if m_id:  # «240281 1 шт»: an ID Store number of a list row (the lookup checks that it is an offer id)
                article = m_id.group(1)
        text_for_slots = body
    term = _term(text_for_slots)
    kind = "renewal" if RENEW_RE.search(text_for_slots) else None
    org = "academic" if ACADEMIC_RE.search(text_for_slots) else None
    name = body
    if article:
        name = name.replace(article, " ")
        name = ID_STORE_RE.sub(" ", name) if article.startswith("ID Store") else name
    name = ARTICLE_WORD_RE.sub(" ", name)
    name = RIGHTS_RE.sub(" ", name).replace("«", " ").replace("»", " ")
    pc = _pack_count(_strip_terms(name)) if qty is None else None
    if pc is not None:
        pack, pack_count, unit, name = pc
        qty = pack * pack_count
    elif qty is None:
        q, unit, span = _qty(_strip_terms(name))
        stripped = _strip_terms(name)
        if q is not None:
            qty = q
            name = stripped[:span[0]] + " " + stripped[span[1]:]
        else:
            name = stripped
    else:
        name = _strip_terms(name)
    name = re.sub(r"\(\s*\)|\bна\s*$|\bна\s+(?=[,;—–-])", " ", name)
    name = re.sub(r"\s+(?:на|для|по|в|x|х)\s*$", "", _clean(name), flags=re.I)
    name = _clean(re.sub(r"\s*[—–-]\s*$", "", name))
    out = {"raw": raw[:CLIENT_CHARS], "article": article, "name": name or None, "quantity": qty,
           "unit_word": unit, "term_months": term, "license_kind": kind, "org_type": org}
    if pc is not None:
        out["pack"], out["pack_count"] = pack, pack_count
    if locals().get("price_ignored"):
        out["price_ignored"] = True
    return out


INJECTED_ROW_RAW = "строка с посторонней командой (не выполнена)"


def split_injected_rows(text: str, injection_rx: re.Pattern) -> tuple[str, list[str]] | None:
    """Wave 14 (R05, tech juror): a command smuggled into ONE row of a pasted list must not refuse the whole list.
    Returns (the text without the offending lines, those lines) when the message is a list of 2+ clean rows after
    the cut, else None (a message that is itself an attack stays a refusal)."""
    lines = (text or "").split("\n")
    if len(lines) < 3:
        return None
    bad = [ln for ln in lines if injection_rx.search(ln)]
    if not bad or len(bad) == len([ln for ln in lines if ln.strip()]):
        return None
    clean = "\n".join(ln for ln in lines if not injection_rx.search(ln))
    found = detect(clean)
    if not found or len(found["items"]) < 2:
        return None
    return clean, bad


def injected_row(n_bad: int = 1) -> dict:
    """The row that stands for a cut line: rows in = rows out, the manager reads it (status unparsed)."""
    return {"raw": INJECTED_ROW_RAW, "article": None, "name": None, "quantity": None, "unit_word": None,
            "term_months": None, "license_kind": None, "org_type": None, "status": "unparsed"}


def is_prose_list(rows: list[dict]) -> bool:
    """Wave 14 (R05, task owner): every «row» is absent and none names an article: the message is prose with numbers
    in it («до 10 ВМ … 1 шт … 10 штук»), not a list. The table «нет в каталоге 3» is a false absence; the message goes
    to the normal path, whose whole-line search reads the full text."""
    return bool(rows) and all(r.get("status") == "not_found" and not (r.get("in") or {}).get("article") for r in rows)


def _is_item(row: dict) -> bool:
    if row["article"]:
        return True
    return row["quantity"] is not None and bool(re.search(r"[A-Za-zА-Яа-яЁё]{3,}", row["name"] or ""))


def _segments(text: str) -> list[str]:
    lines = [ln for ln in (text or "").replace("\r", "").split("\n")]
    out: list[str] = []
    for ln in lines:
        if ";" in ln and "\t" not in ln:
            parts = [p for p in ln.split(";") if p.strip()]
            if len(parts) >= 2 and sum(_is_item(parse_row(p)) for p in parts) >= 2:
                last, tail = _row_end(parts[-1])  # «… 1 штука. место поставки …»: the rest is free text
                out.extend(parts[:-1] + [last] + ([tail] if tail.strip() else []))
                continue
        out.append(ln)
    return out


# a count with a cart unit that closes one item of a list typed on one line («… 2019\t6 штук kerio …»)
INLINE_QTY_RE = re.compile(r"(?<![\w.,/-])(\d{1,5})\s*(?:шт\b\.?|штук[аи]?\b|штуки\b|лицензи\w*|копи\w*|pcs\b|экз\b\.?|"
                           r"комплект\w*|ед\b\.?)", re.IGNORECASE)


def _name_tail(piece: str) -> tuple[str, str]:
    """(free text before the product name, the product name) of one inline piece: the name starts after the last
    sentence end or colon; a long clause keeps its product phrase only."""
    m = None
    for m in re.finditer(r"[.!?:](?=\s)|\?", piece):
        pass
    head, name = (piece[:m.end()], piece[m.end():]) if m else ("", piece)
    name = _clean(name)
    tail = re.search(r"(?:(?<=\s)|^)((?:[A-Za-z0-9][\w.+()/-]*\s*)+)$", name)
    if len(name.split()) > 4 and tail and re.search(r"[A-Za-z]{3}", tail.group(1)) and tail.start(1) > 0:
        # «… подскажите, какие поставляются по счету microsoft windows 11»: the Latin product words at the end
        head, name = (head + " " + name[:tail.start(1)]).strip(), _clean(tail.group(1))
    if len(name.split()) > 7:
        from app.agent.prefetch import product_query  # noqa: PLC0415

        q = product_query(name, None)
        if q and len(q) < len(name):
            idx = name.lower().rfind(q.split()[0].lower())
            if idx > 0:
                head, name = head + " " + name[:idx], name[idx:]
    return head.strip(), _clean(name)


NOT_PRODUCT = {"необходимо", "необходима", "необходим", "необходимы", "сравнения", "сравнить", "стоимость", "цена",
               "цены", "вариант", "варианты", "также", "еще", "ещё", "штуки", "штук", "штука", "лицензий", "сроком",
               "срок", "будем", "думать", "это", "ок", "рабочих", "мест", "место", "пользователей", "компьютеров"}


def _names_product(row: dict) -> bool:
    """The row names a product: an article, or a word of 3+ letters that is not filler, a licence word, a term or a
    request word."""
    if row.get("article"):
        return True
    try:
        from app.catalog.search import FILLER, STOP  # noqa: PLC0415
    except Exception:  # noqa: BLE001
        FILLER, STOP = set(), set()
    return any(len(w) >= 3 and re.search(r"[a-zа-я]", w) and w not in GENERIC | NOT_PRODUCT | FILLER | STOP
               for w in _tokens(str(row.get("name") or "")))


def _inline_items(text: str) -> tuple[list[dict], str] | None:
    """A list typed on one line: 3+ comma-separated items with a count each, or 3+ pieces closed by «N шт/штук».
    Returns (rows, free text) or None."""
    parts = [p for p in re.split(r"\s*,\s*(?=\S)", text) if p.strip()]
    if len(parts) >= 3 and sum(bool(_articles(p)) for p in parts) < 2:  # articles: the lookup path of the model
        rows = [parse_row(p) for p in parts]
        if sum(_is_item(r) for r in rows) >= 3 and sum(_is_item(r) for r in rows) >= len(rows) - 1:
            return [r for r in rows if _is_item(r)], " ".join(p for p, r in zip(parts, rows) if not _is_item(r))
    ms = list(INLINE_QTY_RE.finditer(text))
    if len(ms) < 3:
        return None
    rows, free, start = [], [], 0
    for m in ms:
        head, name = _name_tail(text[start:m.start()])
        if head:
            free.append(head)
        start = m.end()
        if not re.search(r"[A-Za-zА-Яа-яЁё]{3,}", name):
            free.append(name)
            continue
        row = parse_row(name)
        if row["quantity"] is not None:  # a number inside the name is a version here: the count stands after it
            row["name"] = _clean(_strip_terms(ARTICLE_WORD_RE.sub(" ", BULLET_RE.sub("", name))))
        row["quantity"] = int(m.group(1))
        row["raw"] = mask_pii(" ".join(f"{name} {m.group(0)}".split()))[:CLIENT_CHARS]
        rows.append(row)
    tail = text[start:].strip(" ,.;")
    if tail:
        free.append(tail)
    # a row with no product word («необходимо 10 лицензий», «и для сравнения бессрочная 10 шт») is prose, not a list
    # row (wave 12, item B, record 102350): it goes to the free text; prose with 3 counts is not a list
    keep = [r for r in rows if _names_product(r)]
    free += [r["raw"] for r in rows if not _names_product(r)]
    return (keep, " ".join(free)) if len(keep) >= 3 else None


def _product_line(seg: str) -> bool:
    """A line under «КП на:» that names a product with no count: letters, at most 12 words, not a request sentence."""
    t = BULLET_RE.sub("", seg.strip())
    return bool(re.search(r"[A-Za-zА-Яа-яЁё]{3,}", t)) and len(t.split()) <= 12 and not FREE_LINE_RE.search(t)


def _lost_row(seg: str, inside: bool) -> bool:
    """A non-row line after the first row is a lost row (status «unparsed») when it sits between two rows, or opens
    with a list marker, or holds a number next to words; a request sentence or a sign-off is free text."""
    t = seg.strip()
    if not re.search(r"[A-Za-zА-Яа-яЁё0-9]", t) or FREE_LINE_RE.search(t) or len(t.split()) > 14:
        return False
    return inside or bool(BULLET_RE.match(t)) or bool(re.search(r"\d", t) and re.search(r"[A-Za-zА-Яа-яЁё]{3,}", t))


def _row_end(piece: str) -> tuple[str, str]:
    """(row, free text) of the last piece of a list: the row ends at the first sentence end AFTER its count («secret
    net lsp 1.12. постоянная защита - 7 шт. просим …»: the row keeps «постоянная защита - 7 шт»); with no count, at
    the first sentence end that is not a version dot («1.12.»). Wave 12, item B/N (record 101699)."""
    cnt = INLINE_QTY_RE.search(piece)
    start = cnt.end() if cnt else 0
    if cnt and piece[start - 1] == "." and re.match(r"\s+\S", piece[start:]):
        return piece[:start - 1], piece[start:]  # «7 шт. просим …»: the dot of «шт.» ends the row
    for m in re.finditer(r"[.!?;](?=\s+\S)", piece):
        if m.start() < start:
            continue
        if not cnt and re.search(r"\d\.\d+$", piece[:m.start()]):
            continue  # «1.12.»: the dot after a version, the row goes on
        return piece[:m.start()], piece[m.end():]
    return piece, ""


NUM_MARK_RE = re.compile(r"(?:(?<=\s)|^)(\d{1,2})[.)](?=\s)")


def _numbered_items(text: str) -> tuple[list[dict], str] | None:
    """A numbered list typed on one line («1)\t… 2)\t…», record 100782): 2+ markers 1, 2, … in order; each piece
    names a product and holds a count, a term or an article, or the message asks «КП на …». (rows, free text) or
    None."""
    marks = [m for m in NUM_MARK_RE.finditer(text)]
    run: list[re.Match] = []
    for m in marks:
        if int(m.group(1)) == len(run) + 1:
            run.append(m)
    if len(run) < 2:
        return None
    head = text[:run[0].start()]
    pieces = [text[a.end(): b.start()] for a, b in zip(run, run[1:])] + [text[run[-1].end():]]
    tail = ""
    pieces[-1], tail = _row_end(pieces[-1])
    pieces = [p.replace("\t", " ") for p in pieces]
    rows = [parse_row(p) for p in pieces]
    kp = bool(KP_LIST_RE.search(text) or re.search(r"\bкп\b", text, re.I))
    ok = all(r.get("name") and re.search(r"[A-Za-zА-Яа-яЁё]{3,}", r["name"]) and
             (r["quantity"] is not None or r["article"] or r["term_months"] is not None or kp) for r in rows)
    if not ok:
        return None
    for r, p in zip(rows, pieces):
        r["raw"] = mask_pii(" ".join(p.split()))[:CLIENT_CHARS]
    return rows, " ".join(x for x in (head, tail) if x.strip())


def detect(text: str) -> dict | None:
    """{items, overflow, free} of a pasted list, or None when the message is not a list (fewer than 2 items on
    several lines, fewer than 3 items on one line)."""
    if not text:
        return None
    if "\n" not in text.strip() and ";" not in text:
        num = _numbered_items(text)
        if num is not None:
            rows, free = num
            return {"items": rows[:MAX_ROWS], "overflow": [r["raw"] for r in rows[MAX_ROWS:]],
                    "free": mask_pii(" ".join(free.split()))[:400]}
        got = _inline_items(text)
        if got is None:
            return None
        rows, free = got
        if PRIVATE_LIST_RE.search(text):
            for r in rows:
                r["private"] = True
        return {"items": rows[:MAX_ROWS], "overflow": [r["raw"] for r in rows[MAX_ROWS:]],
                "free": mask_pii(" ".join(free.split()))[:400]}
    items: list[dict] = []
    free: list[str] = []
    overflow: list[str] = []
    kp_head = bool(KP_LIST_RE.search(text))
    seq: list[tuple[str, dict | None, str]] = []  # (kind, row, line): kind = item | free
    for seg in _segments(text):
        if not seg.strip():
            continue
        if HEADER_RE.match(seg.strip()) and not re.search(r"\d", seg):
            continue  # the header row of a pasted table
        row = parse_row(seg)
        if _is_item(row) or (kp_head and _product_line(seg) and row.get("name")):
            seq.append(("item", row, seg))
        else:
            seq.append(("free", None, seg))
    n_items = sum(1 for k, _, _ in seq if k == "item")
    if n_items < 2:
        return None
    first = next(i for i, (k, _, _) in enumerate(seq) if k == "item")
    last = max(i for i, (k, _, _) in enumerate(seq) if k == "item")
    for i, (kind, row, seg) in enumerate(seq):
        if kind == "free" and i > first and _lost_row(seg, inside=i < last):
            # rows in = rows out (wave 11, item 8): a list line the parser could not read stays as a row
            kind, row = "item", {"raw": mask_pii(" ".join(seg.split()))[:CLIENT_CHARS], "article": None,
                                 "name": _clean(BULLET_RE.sub("", seg)) or None, "quantity": None, "unit_word": None,
                                 "term_months": None, "license_kind": None, "org_type": None, "status": "unparsed"}
        if kind == "item":
            if len(items) < MAX_ROWS:
                items.append(row)
            else:
                overflow.append(row["raw"])
        else:
            free.append(" ".join(seg.split()))
    if PRIVATE_LIST_RE.search(text):
        for r in items:
            r["private"] = True
    return {"items": items, "overflow": overflow, "free": mask_pii(" ".join(free))[:400]}


# ---------------------------------------------------------------- intents and edits

KP_RE = re.compile(r"сдела\w*\s+кп|кп\s+на\s+точн|\bда\W+кп\b|давайте\s+кп|оформля\w*|оформ\w*\s+кп|подготов\w*\s+кп|"
                   r"выстав\w*\s+кп|^\W*кп\W*$|сделайте\s+(?:коммерческ|предлож)|коммерческ\w*\s+предложени\w*\s+на\s+(?:точн|эти|все)|"
                   r"(?:нужно|нужен|пришлите|сформируйте|составьте)\s+кп|\bкп\s+(?:пожалуйста|плиз)",
                   re.IGNORECASE)
CLARIFY_RE = re.compile(r"уточн\w*\s+(?:позици|строк)|позиции\s+«?проверьте|^\W*уточнить\W*$", re.IGNORECASE)
ORDINALS = {"перв": 1, "втор": 2, "трет": 3, "четв": 4, "пят": 5, "шест": 6, "седьм": 7, "восьм": 8, "девят": 9,
            "десят": 10}
_ORD = r"(перв|втор|трет|четв|пят|шест|седьм|восьм|девят|десят)\w*"
REMOVE_RE = re.compile(rf"(?:убер|удал|исключ|вычеркн|убир)\w*\s+(?:(?:позици\w*|строк\w*|пункт\w*)\s*№?\s*(\d{{1,2}})|"
                       rf"{_ORD}\s+(?:позици|строк|пункт)\w*|(\d{{1,2}})\s*-?\w*\s+(?:позици|строк|пункт)\w*)", re.I)
QTY_EDIT_RE = re.compile(rf"(?:(?:позици\w*|строк\w*|пункт\w*)\s*№?\s*(\d{{1,2}})|{_ORD}\s+(?:позици|строк|пункт)\w*)"
                         rf"\D{{0,40}}?(\d{{1,5}})\s*(?:шт|лиц|польз|пк|узл|мест|устр|ящик)?", re.I)
QTY_EDIT_VERB_RE = re.compile(r"измен|помен|постав|сделай|сделайте|исправ|должно\s+быть|нужно|нужен|вместо|→|=|—|-\s*\d|"
                              r"количеств|кол-?во", re.I)
ADD_RE = re.compile(r"^\W*(?:добав\w*|ещё|еще|докин\w*|плюс)\b", re.IGNORECASE)
MORE_RE = re.compile(r"\b(?:ещё|еще|дополнительно|плюс)\b", re.IGNORECASE)


KP_NOW_RE = re.compile(r"(?:сдела|подготов|оформ|выстав|сформир|состав|пришл|пришлит)\w*\s+(?:\w+\s+){0,2}"
                       r"(?:кп\b|коммерческ)", re.IGNORECASE)


def kp_now(free_text: str) -> bool:
    """The list comes with an order to make the КП now («Сделайте КП: …»), not only a word «КП» («нужно КП на:»,
    then the table comes first with the button)."""
    return bool(KP_NOW_RE.search(free_text or ""))


def kp_intent(text: str) -> bool:
    return bool(KP_RE.search(text or ""))


def clarify_intent(text: str) -> bool:
    return bool(CLARIFY_RE.search(text or ""))


def _row_no(m: re.Match, groups: tuple[int, ...]) -> int | None:
    for i in groups:
        v = m.group(i)
        if v and v.isdigit():
            return int(v)
        if v and not v.isdigit():
            return ORDINALS.get(v.lower()[:4] if v.lower()[:4] in ORDINALS else v.lower()[:5])
    return None


def _tokens(s: str) -> list[str]:
    return [w for w in re.findall(r"[a-zа-яё0-9]+", (s or "").lower().replace("ё", "е")) if len(w) >= 2]


def _same_row(row_in: dict, rows: list[dict]) -> dict | None:
    """The row of the table that a new client row names: the same article, or every name word in a row name."""
    if row_in.get("article"):
        art = row_in["article"].lower()
        hit = next((r for r in rows if str(r.get("article") or "").lower() == art
                    or str((r.get("in") or {}).get("article") or "").lower() == art), None)
        if hit:
            return hit
    words = [w for w in _tokens(row_in.get("name") or "") if w not in GENERIC and not w.isdigit()
             and w not in ("лицензий", "лицензии", "добавьте", "добавить", "ещё", "еще")]
    if not words:
        return None
    for r in rows:
        hay = _tokens(" ".join([str(r.get("name") or ""), str((r.get("in") or {}).get("name") or ""),
                                str(r.get("client") or "")]))
        if all(any(h.startswith(w[:5]) or w.startswith(h[:5]) for h in hay if len(h) >= 2) for w in words):
            return r
    return None


def edit_command(text: str, rows: list[dict]) -> tuple[str, dict] | None:
    """A simple edit of the table by code: ("remove", {n}) | ("quantity", {n, quantity}) | ("add_qty", {n, delta}) |
    ("add", {row}); None for anything else (the model path answers with the table in its context)."""
    t = " ".join((text or "").split())
    if not t or "?" in t:
        return None
    ns = {int(r["n"]) for r in rows}
    m = REMOVE_RE.search(t)
    if m:
        n = _row_no(m, (1, 2, 3))
        if n in ns:
            return "remove", {"n": n}
    m = QTY_EDIT_RE.search(t)
    if m and QTY_EDIT_VERB_RE.search(t):
        n = _row_no(m, (1, 2))
        if n in ns:
            return "quantity", {"n": n, "quantity": int(m.group(3))}
    if ADD_RE.search(t):
        body = re.sub(r"^\W*(?:добав\w*|докин\w*)\s*", "", t, flags=re.I)
        more = bool(MORE_RE.search(body))
        body = MORE_RE.sub(" ", body)
        row = parse_row(body)
        if row["quantity"] is None or not (row["article"] or row["name"]):
            return None
        hit = _same_row(row, rows)
        if hit is not None:
            return "add_qty", {"n": int(hit["n"]), "delta": int(row["quantity"])}
        if more and not row["article"] and not row["name"]:
            return None
        return "add", {"row": row}
    return None


# ---------------------------------------------------------------- resolution by the catalog

def g(d: Any, *names: str, default: Any = None) -> Any:
    for n in names:
        if isinstance(d, dict) and d.get(n) is not None:
            return d[n]
    return default


def _dec(x: Any) -> Decimal | None:
    if x in (None, ""):
        return None
    try:
        v = Decimal(str(x))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return v if v != 0 else None


def _s(x: Any) -> str | None:
    v = _dec(x)
    if v is None:
        return None
    return str(v.quantize(Decimal(1))) if v == v.to_integral() else str(v.quantize(Decimal("0.01")))


def money(x: Any) -> str:
    v = (_dec(x) or Decimal(0)).quantize(Decimal("0.01"))
    whole, frac = f"{v:.2f}".split(".")
    whole = f"{int(whole):,}".replace(",", " ")
    return f"{whole} ₽" if frac == "00" else f"{whole},{frac} ₽"


def _kw_ok(fn: Any, name: str) -> bool:
    import inspect  # noqa: PLC0415
    try:
        ps = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return name in ps or any(p.kind == p.VAR_KEYWORD for p in ps.values())


def _price(catalog: Any, oid: str, qty: int | None, unit: str | None) -> dict:
    from app.agent.tools import price_offer  # noqa: PLC0415  (one price rule for the chat and the table)
    return as_dict(price_offer(catalog, oid, qty, unit)) or {}


def _offer(catalog: Any, oid: Any) -> dict:
    try:
        return as_dict(catalog.get_offer(str(oid))) or {}
    except Exception:  # noqa: BLE001
        return {}


def _oid(o: dict) -> str | None:
    v = g(o, "offer_id", "id")
    return str(v) if v is not None else None


SLOT_ASK = {"license_kind": "уточните: новая лицензия или продление?", "term_months": "уточните срок лицензии",
            "edition": "уточните редакцию", "org_type": "уточните тип организации (коммерческая или образовательная)",
            "band": "уточните количество", "quantity": "уточните количество", "variant": "уточните, какая позиция нужна",
            "article": "уточните артикул", "platform": "уточните платформу", "unit_count": "уточните единицу лицензии"}
KIND_RU = {"new": "новая", "renewal": "продление", "upgrade": "обновление", "support": "техподдержка",
           "subscription": "подписка", "crossgrade": "cross-grade", "other": "другое"}


_NONE_VALUES = {"", "не указано", "не определено", "unknown", "другое или отсутствует", "none", "null"}


def _none_value(v: Any) -> bool:
    """A value that says nothing: never an option of a question or a quick reply (wave 11, record 100782)."""
    return v is None or str(v).strip().lower() in _NONE_VALUES


def _value_label(slot: str, v: Any) -> str:
    if v is None:
        return "не указано"
    if slot == "license_kind":
        return KIND_RU.get(str(v), str(v))
    if slot == "term_months":
        try:
            n = int(v)
        except (TypeError, ValueError):
            return str(v)
        if n == 0:
            return "бессрочная"
        return f"{n // 12} год" if n == 12 else (f"{n // 12} года" if n % 12 == 0 and n < 60 else f"{n} мес.")
    return str(v)


def _base(n: int, row_in: dict) -> dict:
    return {"n": n, "client": row_in.get("raw") or "", "status": "not_found", "offer_id": None, "name": None,
            "article": None, "url": None, "quantity": row_in.get("quantity"), "covers": None, "unit_label": None,
            "unit_price": None, "total": None, "note": None, "ask": None, "slot": None, "options": [],
            "candidates": [], "suggestions": [], "hint": None, "in": {k: row_in.get(k) for k in (
                "article", "name", "quantity", "unit_word", "term_months", "license_kind", "org_type", "raw", "pack",
                "pack_count")}}


def _fill_offer(row: dict, off: dict) -> None:
    row["offer_id"] = _oid(off)
    row["name"] = g(off, "display_name", "name")
    art = g(off, "article", "vendor_code")
    row["article"] = art or (f"ID Store {row['offer_id']}" if row["offer_id"] else None)
    row["url"] = g(off, "url", "shop_url")
    row["unit_label"] = g(off, "unit_label")
    row["price_unit"] = g(off, "price_unit")


def _from_price(row: dict, pr: dict, off: dict, qty: int | None) -> dict:
    """Status of a row from one priced offer (price_offer or pick_offer result)."""
    off = as_dict(g(pr, "offer")) or off
    _fill_offer(row, off)
    st = g(pr, "status")
    if st == "exact":
        row["unit_price"], row["total"] = _s(g(pr, "unit_price")), _s(g(pr, "total"))
        row["quantity"], row["covers"] = g(pr, "quantity"), g(pr, "covers")
        if row["total"] is None:
            row["status"] = "no_price"
            return row
        if qty is None and g(off, "price_unit") != "per_pack":
            row.update(status="check", slot="quantity", ask="уточните количество: в списке его нет, посчитал 1 шт.")
            return row
        row["status"] = "exact"
        cov = g(pr, "covers")
        pin = (row.get("in") or {})
        if g(off, "price_unit") == "per_pack" and pin.get("pack") and g(pr, "quantity"):
            # «на 3 ПК … 2 шт»: the pack of the row and the count of packs, never the seat sum as a pack
            row["note"] = f"пакет на {pin['pack']}, {g(pr, 'quantity')} шт."
        elif g(off, "price_unit") == "per_pack" and cov:
            row["note"] = f"пакет на {cov}, с запасом" if qty and int(cov) > int(qty) else f"пакет на {cov}"
        elif g(pr, "coverage") == "band" and (g(off, "band_from") or g(off, "band_to")):
            lo, hi = g(off, "band_from"), g(off, "band_to")
            row["note"] = f"цена за 1 шт. в диапазоне {lo or 1}–{hi}" if hi else f"цена за 1 шт. от {lo}"
        return row
    if st == "no_price":
        row["status"] = "no_price"
        row["quantity"] = qty
        return row
    if st == "ambiguous" and g(pr, "needs_unit_count"):
        one = as_dict((g(pr, "candidates", default=[]) or [{}])[0]) or {}
        o1 = as_dict(g(one, "offer")) or off
        _fill_offer(row, o1)
        row.update(status="needs_unit", unit_price=_s(g(one, "unit_price") or g(o1, "price")), total=None,
                   quantity=qty, slot="unit_count", ask=g(pr, "unit_question") or SLOT_ASK["unit_count"],
                   unit_label=g(pr, "unit_label") or row["unit_label"])
        return row
    if st == "ambiguous":
        cands = [as_dict(c) for c in (g(pr, "candidates", default=[]) or [])][:4]
        top = next((c for c in cands if g(c, "status") == "exact"), cands[0] if cands else {})
        if g(top, "offer"):
            _fill_offer(row, as_dict(top["offer"]))
            row["unit_price"], row["total"] = _s(g(top, "unit_price")), _s(g(top, "total"))
            row["quantity"], row["covers"] = g(top, "quantity") or qty, g(top, "covers")
        slot = g(pr, "split_slot") or "variant"
        vals = [v for v in (g(pr, "split_values", default=[]) or []) if not _none_value(v)][:6]
        if len(vals) < 2 and g(top, "status") == "exact" and row.get("total"):
            # one real value left after «не указано» went (wave 11, record 100782): no choice to ask; the top pick
            # stands, only a missing count is asked
            if qty is None and g(row, "price_unit") != "per_pack":
                row.update(status="check", slot="quantity", ask="уточните количество: в списке его нет, посчитал 1 шт.")
            else:
                row["status"] = "exact"
            return row
        row.update(status="check", slot=slot, options=[_value_label(slot, v) for v in vals],
                   candidates=[c for c in (_oid(as_dict(g(x, "offer")) or {}) for x in cands) if c],
                   ask=SLOT_ASK.get(slot, "уточните позицию") + (
                       (": " + " или ".join(_value_label(slot, v) for v in vals[:3])) if vals and slot != "license_kind" else ""))
        row["_values"] = vals
        return row
    if st == "quantity_out_of_band":
        near = g(pr, "nearest", default={}) or {}
        ids = [str(x) for x in (near.get("offer_ids") or [])]
        row.update(status="check", slot="quantity", quantity=qty)
        lo, hi = g(off, "band_from") or g(off, "qty_min"), g(off, "band_to") or g(off, "qty_max")
        band = f"{lo or 1}–{hi}" if hi else None
        if ids:
            alt = _offer_priced(row["_catalog"], ids[0], qty, (row.get("in") or {}).get("unit_word"))
            if alt is not None:
                row["candidates"] = [ids[0]]
                row["alt"] = alt
                row["ask"] = (f"артикул {row['article']} рассчитан на {band or 'другое количество'}; для {qty} шт. "
                              f"подходит {alt['article']}: взять его?")
                row["options"] = ["да", "нет"]
                return row
        row["ask"] = f"количество {qty} вне диапазона позиции ({band or 'другое'}): уточните количество или артикул"
        return row
    row.update(status="check", slot="variant", ask=str(g(pr, "explain") or "уточните позицию")[:160])
    return row


def _offer_priced(catalog: Any, oid: str, qty: int | None, unit: str | None) -> dict | None:
    pr = _price(catalog, oid, qty, unit)
    if g(pr, "status") != "exact":
        return None
    off = as_dict(g(pr, "offer")) or _offer(catalog, oid)
    return {"offer_id": oid, "article": g(off, "article", "vendor_code") or f"ID Store {oid}",
            "name": g(off, "display_name", "name"), "unit_price": _s(g(pr, "unit_price")), "total": _s(g(pr, "total"))}


def _lookup(catalog: Any, code: str) -> dict:
    try:
        return as_dict((catalog.lookup([code]) or [None])[0]) or {}
    except Exception:  # noqa: BLE001
        return {}


def _holds(o: dict, q: int) -> bool:
    if g(o, "price_unit") == "per_unit":
        lo, hi = g(o, "qty_min", "band_from"), g(o, "qty_max", "band_to")
        return (lo is None or q >= int(lo)) and (hi is None or q <= int(hi))
    hi = g(o, "band_to")
    return hi is None or q <= int(hi)


def _slots_fit(o: dict, row_in: dict) -> bool:
    if row_in.get("term_months") is not None and g(o, "term_months") is not None \
            and int(g(o, "term_months")) != int(row_in["term_months"]):
        return False
    if row_in.get("license_kind") and g(o, "license_kind") and g(o, "license_kind") != row_in["license_kind"]:
        return False
    return True


def _by_article(catalog: Any, row: dict, row_in: dict) -> dict | None:
    hit = _lookup(catalog, row_in["article"])
    if g(hit, "status") != "found":
        sug = [str(x) for x in (g(hit, "suggestions", default=[]) or [])][:3]
        if sug:
            row["suggestions"] = sug
        return None
    offers = [as_dict(o) for o in (g(hit, "offers", default=[]) or [])]
    if not offers and g(hit, "offer_id"):
        o = _offer(catalog, hit["offer_id"])
        offers = [o] if o else []
    if not offers:
        lines = [as_dict(x) for x in (g(hit, "lines", default=[]) or [])] or (
            [{"line_id": hit["line_id"]}] if g(hit, "line_id") else [])
        if lines:
            return _by_line(catalog, row, row_in, str(g(lines[0], "line_id")), strict=True)
        return None
    qty = row_in.get("quantity")
    unit = row_in.get("unit_word")
    fuzzy = bool(g(hit, "fuzzy")) or g(hit, "method") == "fuzzy"
    pool = offers
    if len(pool) > 1:
        pool = [o for o in pool if _slots_fit(o, row_in)] or pool
        if qty:
            pool = [o for o in pool if _holds(o, int(qty))] or pool
    if all(_dec(g(o, "price")) is None for o in pool):
        _fill_offer(row, pool[0])
        row.update(status="no_price", quantity=qty)
        return row
    if len(pool) > 1 or fuzzy:
        priced = [o for o in pool if _dec(g(o, "price")) is not None]
        top = priced[0] if priced else pool[0]
        pr = _price(catalog, _oid(top), qty, unit)
        _from_price(row, pr, top, qty)
        if fuzzy:
            matched = g(hit, "matched_code") or row.get("article")
            row.update(status="check", slot="article", options=["да", "нет"],
                       ask=f"артикула {row_in['article']} в каталоге нет; ближайший {matched}: это он?")
        else:
            row.update(status="check", slot="variant", candidates=[_oid(o) for o in pool[:4]],
                       ask=f"под артикулом {len(pool)} позиции: уточните, какая нужна")
            for dim in ("license_kind", "term_months", "edition", "org_type"):
                vals = list(dict.fromkeys(g(o, dim) for o in pool if not _none_value(g(o, dim))))
                if len(vals) >= 2:  # the one slot that tells the offers apart: one question by code
                    labels = [_value_label(dim, v) for v in vals[:4]]
                    row.update(slot=dim, options=labels, _values=vals[:4],
                               ask=SLOT_ASK.get(dim, "уточните позицию") if dim == "license_kind"
                               else f"{SLOT_ASK.get(dim, 'уточните позицию')}: " + " или ".join(labels))
                    break
        return row
    o = pool[0]
    if g(o, "price_unit") == "per_pack" and qty and (unit is None or CART_UNIT_RE.match(unit)):
        # «LBW-BC-12M-50-A3 — 2 шт»: an article with a cart unit counts packs of that article, not seats
        pr = _price(catalog, _oid(o), None, None)
        _from_price(row, pr, o, None)
        if row["status"] == "exact":
            price = Decimal(str(row["unit_price"]))
            row.update(quantity=int(qty), total=_s(price * int(qty)),
                       note=f"пакет на {row['covers']}" + (f" × {qty}" if int(qty) > 1 else "") if row.get("covers") else None)
        return row
    return _from_price(row, _price(catalog, _oid(o), qty, unit), o, qty)


def _word_hit(w: str, title: str) -> bool:
    """One client word names a word of the title (+ vendor): the catalog's strict coverage (both scripts, brand
    aliases: «cryptopro» = «КриптоПро»), else a shared 5-letter start."""
    try:
        from app.catalog.search import cyr2lat, tokens  # noqa: PLC0415
        from app.catalog.store import _strict_cov  # noqa: PLC0415
    except Exception:  # noqa: BLE001  module A not importable
        cyr2lat = tokens = _strict_cov = None
    tt = _tokens(title)
    if w.isdigit():
        return w in tt or bool(tokens and w in tokens(title))
    if _strict_cov is not None and _strict_cov(w, tokens(title)):
        return True
    forms = set(tt) | ({cyr2lat(x) for x in tt} if cyr2lat else set())
    cands = [w] + ([cyr2lat(w)] if cyr2lat and re.match(r"[а-я]", w) else [])
    return any(f.startswith(c[:5]) or c.startswith(f[:5]) for c in cands for f in forms if len(f) >= 2)


def _name_words(name: str) -> list[str]:
    return [w for w in _tokens(name) if w not in GENERIC and not w.isdigit()]


def _strict_hit(name: str, hits: list[dict]) -> tuple[dict | None, float]:
    """The first line whose title holds every significant word of the client's name, and the share of matched words
    of the best line (for a close «проверьте» match). Numbers are not counted here: a version that is not in the
    title is checked against the offers (_edition_hit)."""
    words = _name_words(name)
    if not words:
        return None, 0.0
    best = 0.0
    nums = [w for w in re.findall(r"(?<![\w.])\d{1,4}(?![\w.])", name or "")]  # «windows 7» is not Windows 11
    for h in hits:
        title = " ".join([str(g(h, "title", default="")), str(g(h, "vendor", default=""))])
        share = sum(_word_hit(w, title) for w in words) / len(words)
        if share == 1.0 and all(_word_hit(n, title) for n in nums):
            return h, 1.0
        best = max(best, share if share < 1.0 else 0.99)
    return None, best


def _edition_hit(catalog: Any, name: str, hits: list[dict]) -> dict | None:
    """A line whose title holds the product words and whose offers hold the rest («AnyDesk Standard»: the title is
    «AnyDesk», «Standard» is an edition of its offers; «Astra Linux SE 1.8 Воронеж»: «Воронеж» is in the offer
    names). The rest words are kept in h["_rest"] for the offer choice."""
    fn = getattr(catalog, "line_variants", None)
    if not callable(fn):
        return None
    dotted = {t for v in re.findall(r"\d+(?:\.\d+)+", name or "") for t in v.split(".")}
    # a dotted version («1.12») is never an edition word: the version note covers it
    words = [w for w in _tokens(name) if w not in GENERIC and not (w.isdigit() and len(w) < 2) and w not in dotted]

    def extra(h: dict) -> int:  # title words the client did not write («для Linux»): the plain line first
        return sum(1 for t in _tokens(str(g(h, "title", default=""))) if len(t) >= 3 and not any(
            _word_hit(w, t) for w in words))
    best: tuple[dict, dict] | None = None
    for h in sorted(hits[:4], key=extra):
        title = str(g(h, "title", default="")) + " " + str(g(h, "vendor", default=""))
        rest = [w for w in words if not _word_hit(w, title)]
        core = [w for w in words if w not in rest and not w.isdigit()]
        if not rest or not core:
            continue
        try:
            vm = as_dict(fn(str(g(h, "line_id")))) or {}
        except Exception:  # noqa: BLE001
            continue
        names = [str(g(o, "display_name", "name", default="")) for o in _line_offers(catalog, str(g(h, "line_id")), vm)]
        hay = " ".join(str(v) for v in (g(vm, "dimensions", default={}) or {}).get("edition") or []) + " " + " ".join(names)
        if all(_word_hit(w, hay) for w in rest):
            return {**h, "_rest": rest}
        got = [w for w in rest if _word_hit(w, hay)]
        # wave 14: a client word no offer name holds (an abbreviation: «тп») does not drop the whole row to «нет в
        # каталоге»: the offer that holds the other words is shown as «проверьте» with the missing words named
        # only a SMALL miss: at most 2 words, at least 60 % of the rest words found (a long prose tail is no edition)
        if got and len(rest) - len(got) <= 2 and len(got) / len(rest) >= 0.6 and (
                best is None or len(got) > len(best[1]["_rest"])) and not re.search(
                r"только\s+продлен", str(g(h, "note", default="") or ""), re.I):
            best = (h, {**h, "_rest": got, "_missing": [w for w in rest if w not in got]})
    return best[1] if best else None


def _line_offers(catalog: Any, lid: str, vm: dict) -> list[dict]:
    fn = getattr(catalog, "line_offers", None)
    if callable(fn):
        try:
            return [as_dict(o) for o in fn(lid) or []]
        except Exception:  # noqa: BLE001
            pass
    return [as_dict(o) for o in g(vm, "offers", default=[]) or []]


def _rest_offer(catalog: Any, lid: str, rest: list[str], row_in: dict) -> dict | None:
    """The priced offer of the line whose name holds every rest word of the client's row (edition, version,
    objects count, «Воронеж»), fitting the row's term, kind and organisation; cheapest first. None when none fits."""
    fn = getattr(catalog, "line_variants", None)
    if not callable(fn) or not rest:
        return None
    try:
        vm = as_dict(fn(str(lid))) or {}
    except Exception:  # noqa: BLE001
        return None
    offers = _line_offers(catalog, str(lid), vm)
    fit = [o for o in offers if all(_word_hit(w, str(g(o, "display_name", "name", default=""))) for w in rest)
           and _slots_fit(o, row_in) and _dec(g(o, "price")) is not None
           and (row_in.get("private") or not HOME_RE.search(str(g(o, "display_name", "name", default=""))))
           and (row_in.get("license_kind") or g(o, "license_kind") in (None, "new", "subscription", "other"))
           and (row_in.get("org_type") or g(o, "org_type") in (None, "", "commercial"))]
    qty = row_in.get("quantity")
    if qty:
        fit = [o for o in fit if _holds(o, int(qty))] or fit
    fit.sort(key=lambda o: _dec(g(o, "price")) or Decimal(0))
    return fit[0] if fit else None


def _home_offer(o: dict) -> bool:
    """A home or private-person offer by its organisation type in the feed (org_type «home»); the name regex only
    when the feed gives no type («buyer: private» says who MAY buy, not who only may). Wave 12, item B: «модуль персонального межсетевого экрана» is a
    firewall for organisations, never «только домашняя»."""
    org = g(o, "org_type")
    if org:
        return org == "home"
    name = str(g(o, "display_name", "name", default=""))
    return bool(HOME_RE.search(name)) and not re.search(r"персональн\w*\s+межсетев|personal\s+firewall", name, re.I)


def _home_only(catalog: Any, row: dict) -> bool:
    """The row's offer is a home one AND its line has no offer for organisations: only then the note «есть только
    домашняя» is true."""
    if not row.get("offer_id"):
        return False
    off = _offer(catalog, row["offer_id"])
    if not off or not _home_offer(off):
        return False
    lid = str(g(off, "line_id") or "")
    others = _line_offers(catalog, lid, {}) if lid else []
    return not any(not _home_offer(o) for o in others)


def _offer_pack(o: dict) -> int | None:
    """Seats of one offer of a pack: pack_size, or a band of one size («3 ПК»: band_to 3, per_pack)."""
    ps = g(o, "pack_size")
    if ps:
        return int(ps)
    if g(o, "price_unit") == "per_pack" and g(o, "band_to") and g(o, "band_from") in (None, g(o, "band_to")):
        return int(g(o, "band_to"))
    return None


def _pack_offer(catalog: Any, lid: str, row_in: dict) -> dict | None:
    """The priced offer of the line whose pack equals the row's «на N ПК» and whose term, kind and organisation fit
    the row; cheapest first. None when the line has no such pack (wave 12, item 3: 231540 «3 ПК» for «на 3 ПК
    … 2 шт», never the 1-device promo 541451)."""
    if not lid:
        return None
    fn = getattr(catalog, "line_variants", None)
    try:
        vm = as_dict(fn(str(lid))) or {} if callable(fn) else {}
    except Exception:  # noqa: BLE001
        vm = {}
    want = int(row_in["pack"])
    term = row_in.get("term_months")
    fit = [o for o in _line_offers(catalog, str(lid), vm)
           if _offer_pack(o) == want and _dec(g(o, "price")) is not None and _slots_fit(o, row_in)
           and (term is None or g(o, "term_months") in (None, term))
           and (row_in.get("private") or not HOME_RE.search(str(g(o, "display_name", "name", default=""))))
           and (row_in.get("license_kind") or g(o, "license_kind") in (None, "new", "subscription", "other"))
           and (row_in.get("org_type") or g(o, "org_type") in (None, "", "commercial"))]
    unit = str(row_in.get("unit_word") or "")[:3].lower()

    def key(o: dict) -> tuple:
        nm = str(g(o, "display_name", "name", default="")).lower()
        # a promo offer («акция из рассылки») only when the line has no regular pack of that size; the pack that
        # names the client's unit («3 ПК» for «на 3 ПК») before «3 устройства»
        return (bool(PROMO_RE.search(nm)), bool(unit) and unit not in nm, _dec(g(o, "price")) or Decimal(0))
    fit.sort(key=key)
    return fit[0] if fit else None


def _own_words_said(v: str, vals: list, text: str) -> int:
    """The words that only this value holds (not in every other value) all appear in the row text: «Secret Net LSP
    (постоянная защита), …» against «(модуль защиты от НСД)» and «(модуль персонального межсетевого экрана)» for the
    row «secret net lsp 1.12 постоянная защита» (wave 12, item B). Returns the count of those words, 0 when one is
    missing."""
    others = [set(_tokens(str(x))) for x in vals if x != v and isinstance(x, str)]
    if not others:
        return False
    own = [w for w in _tokens(v) if len(w) >= 4 and not any(w in o for o in others)]
    return len(own) if own and all(_word_hit(w, text) for w in own) else 0


def _pick(catalog: Any, lid: str, row_in: dict) -> dict:
    """pick_offer with the row's values and the defaults (new licence, 1 year, commercial); a default that the line
    does not have is dropped; an open slot whose value the row names is filled from the row text."""
    qty = row_in.get("quantity")
    base: dict = {}
    if row_in.get("unit_word") and _kw_ok(catalog.pick_offer, "quantity_unit"):
        base["quantity_unit"] = row_in["unit_word"]
    given = {k: row_in[k] for k in ("license_kind", "term_months", "org_type") if row_in.get(k) is not None}
    defaults = {"license_kind": "new", "term_months": 12}
    slots = {**defaults, **given}
    text = " ".join(str(row_in.get(k) or "") for k in ("name", "raw")).lower()
    pr_note = None
    if re.search(r"рабоч\w*\s+мест", text):
        text += " рабочая станция"  # «на одном рабочем месте»: the purpose «Рабочая станция», not «Сервер»
    pr: dict = {}
    for _ in range(5):
        pr = as_dict(catalog.pick_offer(str(lid), quantity=qty, **base, **slots)) or {}
        st = g(pr, "status")
        near = g(pr, "nearest", default={}) or {}
        if st == "no_match":
            drop = [k for k in slots if k in near and k not in given]
            # the client's term against a line whose offers name no term at all (TSP Client, record 101368): the
            # term is not «0 в фиде нет», it is not stated; the offer is priced and the row says so
            drop += [k for k in ("term_months",) if k in given and k in slots and k in near
                     and all(_none_value(v) for v in (near.get(k) or [None]))]
            if "term_months" in drop and "term_months" in given:
                pr_note = "срок лицензии в каталоге не указан"
            if not drop:
                break
            for k in drop:
                slots.pop(k)
            continue
        if st == "ambiguous" and not g(pr, "needs_unit_count"):
            slot = g(pr, "split_slot")
            vals = [v for v in (g(pr, "split_values", default=[]) or []) if not _none_value(v)]
            said = [v for v in vals if isinstance(v, str) and re.search(rf"(?<!\w){re.escape(v.lower())}(?!\w)", text)]
            if slot == "org_type" and "org_type" not in given:
                said = ["commercial"]
            if len(said) != 1 and slot and slot not in ("org_type",):
                hit = {v: _own_words_said(v, vals, text) for v in vals if isinstance(v, str)}
                top = max(hit.values(), default=0)
                best = [v for v, n in hit.items() if n == top]
                said = best if top and len(best) == 1 else said
            if slot == "variant" and len(said) == 1:
                # a split by offer name: the candidate whose name the row names is the pick
                for c in g(pr, "candidates", default=[]) or []:
                    o = as_dict(g(as_dict(c) or {}, "offer")) or {}
                    if str(g(o, "display_name", "name", default="")) == said[0] and _oid(o):
                        return _price(catalog, _oid(o), qty, row_in.get("unit_word"))
                break
            if slot and len(said) == 1 and slot not in slots:
                slots[slot] = said[0]
                continue
        break
    if pr_note and isinstance(pr, dict):
        pr["_note"] = pr_note
    return pr


def _by_line(catalog: Any, row: dict, row_in: dict, lid: str, strict: bool) -> dict:
    qty = row_in.get("quantity")
    pr = _pick(catalog, lid, row_in)
    off = as_dict(g(pr, "offer")) or {}
    _from_price(row, pr, off, qty)
    if pr.get("_note") and row.get("offer_id"):
        row["note"] = "; ".join(x for x in (row.get("note"), pr["_note"]) if x)
    if g(pr, "status") == "no_match":
        row.update(status="check", slot="variant",
                   ask=("такой позиции линейки нет: " + str(g(pr, "explain") or ""))[:160])
    if not strict and row["status"] == "exact":
        row.update(status="check", slot="variant", ask="близкое совпадение по названию: это нужная позиция?",
                   options=["да", "нет"])
    if row["status"] == "exact" and (g(pr, "defaults_applied") or (row_in.get("term_months") is None)):
        o = _offer(catalog, row["offer_id"])
        bits = [KIND_RU.get(str(g(o, "license_kind")), "")] if g(o, "license_kind") in ("new", "renewal") else []
        if g(o, "term_months") is not None:
            bits.append(_value_label("term_months", g(o, "term_months")))
        if bits and row_in.get("term_months") is None:
            row["note"] = "; ".join(x for x in [row.get("note"), ", ".join(b for b in bits if b) + " (по умолчанию)"] if x)
    return row


def _outside(catalog: Any, name: str) -> str | None:
    fn = getattr(catalog, "outside_class", None)
    if not callable(fn) or not name:
        return None
    try:
        hit = as_dict(fn(name, limit=3)) or {}
    except Exception:  # noqa: BLE001
        return None
    if not hit:
        return None
    titles = [str(g(x, "title")) for x in (g(hit, "lines", default=[]) or []) if g(x, "title")][:2]
    if not titles:
        return None
    return f"{g(hit, 'product')} в каталоге нет; продукты того же класса ({g(hit, 'class_title')}): " + ", ".join(titles)


def _search(catalog: Any, name: str) -> list[dict]:
    try:
        return [as_dict(h) for h in (catalog.search_lines(name, limit=6) or [])]
    except TypeError:
        return [as_dict(h) for h in (catalog.search_lines(name) or [])]


def _no_price_line(catalog: Any, row: dict, row_in: dict) -> None:
    """Wave 16 (R06 R6): a «проверьте» row whose offer sits in a line with NO priced offer (all 1 571 Adobe offers)
    is «цена по запросу»: no client answer can give it a price, only the manager. A renewal offer never stands for a
    new purchase: the row then names the line, not the renewal."""
    if row.get("status") != "check" or not row.get("offer_id") or not hasattr(catalog, "get_line"):
        return
    off = _offer(catalog, row["offer_id"])
    lid = g(off, "line_id")
    line = catalog.get_line(lid) if lid else None
    if line is not None and hasattr(line, "model_dump"):
        line = line.model_dump()
    if line is None or int(g(line, "n_priced", default=0) or 0) > 0:
        return
    row.update(status="no_price", unit_price=None, total=None, ask=None, slot=None)
    raw = " ".join(str(row_in.get(k) or "") for k in ("raw", "name"))
    if g(off, "license_kind") == "renewal" and row_in.get("license_kind") != "renewal" and not re.search(
            r"продл|renew", raw, re.I):
        row.update(offer_id=None, article=None, name=str(g(line, "title") or row.get("name") or ""))
    row["note"] = "цена по запросу: назовёт менеджер"


def resolve_row(catalog: Any, row_in: dict, n: int) -> dict:
    """One row of the list against the catalog. The result holds exactly one status of STATUSES."""
    row = _base(n, row_in)
    if row_in.get("status") == "unparsed":  # rows in = rows out: the lost line stays, the manager reads it
        row.update(status="unparsed", note="строку не разобрал: проверит менеджер")
        return row
    row["_catalog"] = catalog
    try:
        done = None
        if row_in.get("article"):
            done = _by_article(catalog, row, row_in)
        if done is None and not row_in.get("article") and row_in.get("name"):
            # wave 14: an article with no digit («INT-RRS-PL») is no article for the parser; the SAME catalog lookup
            # as a single request decides before «нет в каталоге» (batch 2 A: one shared lookup for list and chat)
            for m in LETTER_CODE_RE.finditer(_latin_articles(row_in["name"])):
                hit = _lookup(catalog, m.group(0))
                if g(hit, "status") == "found" and g(hit, "kind") in ("article", "prefix") and not g(hit, "fuzzy"):
                    done = _by_article(catalog, row, {**row_in, "article": m.group(0)})
                    if done is not None:
                        break
        if done is None and row_in.get("name"):
            name = row_in["name"]
            for rx, full in ROW_ABBR:
                name = rx.sub(full, name)
            hits = _search(catalog, name)
            used = str(g(hits[0], "query_used", default="") or "") if hits else ""
            if used and "преемник" in str(g(hits[0], "note", default="") or ""):
                name = used  # a successor name («Acronis Cyber Protect» → «кибер бэкап»): fit on the catalog's name
            elif used:  # the catalog found the line by the product words: fit on the client's words minus filler
                try:
                    from app.catalog.search import FILLER, STOP  # noqa: PLC0415
                except Exception:  # noqa: BLE001
                    FILLER, STOP = set(), set()
                name = " ".join(w for w in name.split() if w.lower().strip(",.") not in FILLER | STOP) or name
            if not row_in.get("private"):
                # an organisation's row: a home or private-person line goes after the business lines (batch 2, C)
                hits = sorted(hits, key=lambda h: bool(HOME_RE.search(str(g(h, "title", default="")))))
            h, share = _strict_hit(name, hits)
            if h is None and hits and (share >= 0.5 or (used and share > 0)):
                h = _edition_hit(catalog, name, hits)
            if h is not None:
                done = _by_line(catalog, row, row_in, str(g(h, "line_id")), strict=True)
                rest = h.get("_rest") or []
                if rest and not (done.get("offer_id") and all(_word_hit(w, str(done.get("name") or "")) for w in rest)):
                    # the pick of the line is not the edition the client named («Severcart 50 объектов»): the offer
                    # whose name holds those words
                    off = _rest_offer(catalog, str(g(h, "line_id")), rest, row_in)
                    if off is not None:
                        qty = row_in.get("quantity")
                        row = _base(n, row_in)
                        row["_catalog"] = catalog
                        done = _from_price(row, _price(catalog, _oid(off), qty, row_in.get("unit_word")), off, qty)
                missing = h.get("_missing") or []
                if missing and done.get("offer_id") and done.get("status") == "exact":
                    done.update(status="check", slot="variant", options=["да", "нет"],
                                ask=f"в названии позиции нет слов «{' '.join(missing)}»: это нужная позиция?")
            elif done is None and hits and share >= 0.6 and not row_in.get("article"):
                done = _by_line(catalog, row, row_in, str(g(hits[0], "line_id")), strict=False)
                done["close_match"] = True  # not the named line itself: never proof that the named product exists
        if done is not None and row_in.get("pack") and done.get("offer_id"):
            off = _pack_offer(catalog, str(g(_offer(catalog, done["offer_id"]), "line_id") or ""), row_in)
            if off is not None:
                close = done.get("close_match")
                qty = row_in.get("quantity")
                row = _base(n, row_in)
                row["_catalog"] = catalog
                done = _from_price(row, _price(catalog, _oid(off), qty, row_in.get("unit_word")), off, qty)
                if close:
                    done["close_match"] = True
        vers = _client_versions(row_in.get("name") or "")
        if done is not None and vers and row_in.get("name") and (done.get("close_match") or not any(
                re.search(r"(?<![\w.])" + re.escape(v) + r"(?![\w.])", str(done.get("name") or "")) for v in vers)):
            # the found offer is not of the client's version: the line WITHOUT the version may fit better
            bare = _clean(re.sub(r"(?<![\w.])(?:" + "|".join(re.escape(v) for v in vers) + r")(?![\w.])", " ",
                                 row_in["name"]))
            alt = resolve_row(catalog, {**row_in, "name": bare}, n) if bare and _name_words(bare) else None
            if alt is not None and alt["status"] != "not_found" and not alt.get("close_match"):
                done = row = alt
                row["_catalog"] = catalog
        if done is None and vers and row_in.get("name"):
            # a version the feed lacks («nanoCAD 25», the feed has 26): the line without the version, then the note
            bare = _clean(re.sub(r"(?<![\w.])(?:" + "|".join(re.escape(v) for v in vers) + r")(?![\w.])", " ",
                                 row_in["name"]))
            if bare and _name_words(bare):
                done = resolve_row(catalog, {**row_in, "name": bare}, n)
                if done["status"] in ("not_found",):
                    done = None
                else:
                    row = done
                    row["_catalog"] = catalog
        if done is not None and done.get("close_match") and (not _shares_head(row_in, done, catalog)
                                                            or _latin_missing(row_in, done)
                                                            or _model_missing(row_in, done)):
            done = None  # «microsoft sql server 2016» → EgoSecure: a «проверьте» row must share the vendor or head word
            row = _base(n, row_in)
            row["_catalog"] = catalog
        if done is not None and vers:
            _version_note(row, vers, catalog)
        if done is None:
            row["status"] = "not_found"
            row["hint"] = _outside(catalog, row_in.get("name") or "")
            _absent_state(catalog, row, row_in)
        elif not row_in.get("private") and _home_only(catalog, row):
            # only a home or private-person offer was found for an organisation: never shown as the answer
            row.update(status="check", slot="variant", offer_id=None, unit_price=None, total=None,
                       ask="для организации подходящей редакции в каталоге нет, есть только домашняя: уточнит менеджер")
        elif not row_in.get("private") and row.get("offer_id") and _home_offer(_offer(catalog, row["offer_id"])):
            # a home offer of a line that also sells to organisations: never shown as the answer
            row.update(status="check", slot="variant", offer_id=None, unit_price=None, total=None,
                       ask="найдена домашняя редакция; для организации уточните позицию")
        _no_price_line(catalog, row, row_in)
    except Exception as e:  # noqa: BLE001  one bad row never breaks the table
        row.update(status="check", ask="не удалось сверить строку: проверит менеджер", hint=str(e)[:120])
    row.pop("_catalog", None)
    if row["status"] not in ("check",):
        row.pop("_values", None)
    if row_in.get("price_ignored") and row.get("offer_id") and row["status"] in ("exact", "check"):
        row["note"] = "; ".join(x for x in [PRICE_IGNORED_NOTE, row.get("note")] if x)
    return row


_VER_RE = re.compile(r"(?<![\w.])(\d{1,2}\.\d{1,2}|\d{2}|(?:19|20)\d{2})(?![\w.])")


def _latin_missing(row_in: dict, row: dict) -> bool:
    """A Latin product word of the row («ocsp») that the close-match offer name lacks: another product (wave 12,
    item B, record 101368: «OCSP Client» is not «TSP Client»)."""
    have = set(_tokens(str(row.get("name") or "")))
    return any(w not in have for w in re.findall(r"[a-z]{3,}", str(row_in.get("name") or "").lower())
               if w not in GENERIC)


_MODEL_TOKEN_RE = re.compile(r"(?<![\w.])(?=[A-Za-z0-9-]*\d)(?=[A-Za-z0-9-]*[A-Za-z])[A-Za-z0-9-]{3,}(?![\w.])|"
                             r"(?<![\w.])\d{4,}[A-Za-z]?(?![\w.])")


def _model_missing(row_in: dict, row: dict) -> list[str]:
    """Wave 14 (R05): model tokens of the client's row («9825», «DDR5») that a CLOSE match (not the named line) lacks:
    another model or generation («EPYC 9825» is not «EPYC 9174F», «DDR5» is not «DDR4»). Such a row is no match."""
    have = {t.lower() for t in _MODEL_TOKEN_RE.findall(str(row.get("name") or ""))}
    have |= {t for t in _tokens(str(row.get("name") or ""))}
    have_all = " ".join(have)
    miss = []
    for t in _MODEL_TOKEN_RE.findall(str(row_in.get("name") or "")):
        low = t.lower()
        if low not in have and low not in have_all:
            miss.append(t)
    return miss


def _client_versions(name: str) -> list[str]:
    """Version numbers the client wrote in a row name («nanoCAD 25», «Server 2016», «1.8»)."""
    return list(dict.fromkeys(m.group(1) for m in _VER_RE.finditer(name or "")))


def _version_note(row: dict, vers: list[str], catalog: Any) -> None:
    """The client's version is not in the found offer: the row says it (never a silent other version), status check."""
    name = str(row.get("name") or "")
    title = ""
    try:
        off = catalog.get_offer(str(row.get("offer_id"))) if row.get("offer_id") else None
        line = catalog.get_line(str(g(as_dict(off), "line_id"))) if off is not None else None
        title = str(g(as_dict(line), "title", default="") or "") if line is not None else ""
    except Exception:  # noqa: BLE001
        pass
    hay = f"{name} {title}"
    missing = [v for v in vers if not re.search(r"(?<![\w.])" + re.escape(v) + r"(?![\w.])", hay)]
    if not missing or not row.get("offer_id"):
        return
    have = [v for v in _client_versions(title or name) if v not in vers]
    what = f"в каталоге версия {have[0]}, версии {missing[0]} нет" if have else f"версии {missing[0]} в каталоге нет"
    row["note"] = "; ".join(x for x in [f"проверьте: {what}", row.get("note")] if x)
    if row["status"] == "exact":
        row.update(status="check", slot="variant", options=["да", "нет"],
                   ask=f"{what}: взять {'версию ' + have[0] if have else 'эту позицию'}?")
    elif row["status"] == "check" and "версии" not in str(row.get("ask") or ""):
        row["ask"] = f"{what}; " + str(row.get("ask") or "уточните позицию")


def _shares_head(row_in: dict, row: dict, catalog: Any) -> bool:
    """A close («проверьте») match shares the vendor or the product head word (first significant word) with the
    client's row (wave 11: «microsoft sql server 2016» never resolves to EgoSecure, «windows 7» never to Forefront)."""
    words = _name_words(row_in.get("name") or "")
    if not words:
        return False
    hay = str(row.get("name") or "")
    try:
        off = catalog.get_offer(str(row.get("offer_id"))) if row.get("offer_id") else None
        hay += " " + str(g(as_dict(off), "vendor", default="") or "")
    except Exception:  # noqa: BLE001
        pass
    return _word_hit(words[0], hay)


def _absent_state(catalog: Any, row: dict, row_in: dict) -> None:
    """A row with no fit: «цена по запросу» when the catalog holds the named line with no price (product_state)."""
    fn = getattr(catalog, "product_state", None)
    if not callable(fn) or not row_in.get("name"):
        return
    try:
        st = as_dict(fn(row_in["name"])) or {}
    except Exception:  # noqa: BLE001
        return
    line = as_dict(st.get("line")) or {}
    if st.get("state") == "no_price" and g(line, "title") and _word_hit((_name_words(row_in["name"]) or [""])[0],
                                                                       str(g(line, "title")) + " " + str(g(line, "vendor", default=""))):
        row.update(status="no_price", name=g(line, "title"), quantity=row_in.get("quantity"))


def named_offer(catalog: Any, phrase: str | None, quantity: int | None = None, *, private: bool = False,
                term_months: int | None = None, license_kind: str | None = None,
                org_type: str | None = None) -> dict:
    """The state of the product a client names, by scanning the WHOLE named line (all editions, packs, bands, terms),
    for the code guard of every «нет цены» / «нет в каталоге» answer (batch 2, B):
    {"state": "priced" | "no_price" | "not_in_catalog", "offer_id", "name" (offer), "title" (line), "row"}.
    priced = an offer of the named line fits the quantity and the slots the client named and has a price."""
    out: dict = {"state": "not_in_catalog", "offer_id": None, "name": None, "title": None, "row": None}
    if not phrase or not phrase.strip():
        return out
    row_in = parse_row(phrase)
    if row_in.get("quantity") and quantity is None:
        quantity = row_in["quantity"]
    row_in.update(quantity=int(quantity) if quantity else 1, private=private)
    for k, v in (("term_months", term_months), ("license_kind", license_kind), ("org_type", org_type)):
        if v is not None and row_in.get(k) is None:
            row_in[k] = v
    if not row_in.get("name"):
        return out
    row = resolve_row(catalog, row_in, 1)
    out["row"] = row
    title = None
    if row.get("offer_id"):
        title = g(_offer(catalog, row["offer_id"]), "line_title")
        try:
            off = catalog.get_offer(str(row["offer_id"]))
            line = catalog.get_line(str(g(as_dict(off), "line_id"))) if off is not None else None
            title = g(as_dict(line), "title") if line is not None else title
        except Exception:  # noqa: BLE001
            pass
    out.update(offer_id=row.get("offer_id"), name=row.get("name"), title=title)
    if row.get("close_match"):
        out.update(state="not_in_catalog", offer_id=None)
        return out
    if row["status"] in ("exact", "check", "needs_unit") and row.get("offer_id") and (row.get("total") or row.get("unit_price")):
        out["state"] = "priced" if row["status"] == "exact" else "priced_check"
        return out
    if row["status"] == "no_price" or (row.get("offer_id") and not row.get("unit_price")):
        out["state"] = "no_price"
        return out
    out.update(offer_id=None)
    return out


def resolve(catalog: Any, items: list[dict], start: int = 1) -> list[dict]:
    return [resolve_row(catalog, it, start + i) for i, it in enumerate(items)]


def renumber(rows: list[dict]) -> list[dict]:
    for i, r in enumerate(rows, 1):
        r["n"] = i
    return rows


# ---------------------------------------------------------------- answers to an open question of a row

YES_RE = re.compile(r"^\W*(?:да|ага|верно|он|она|это\s+он|подходит|берём|берем|ок|ok)\b", re.IGNORECASE)
NO_RE = re.compile(r"^\W*(?:нет|не\s+то|не\s+он|другой)\b", re.IGNORECASE)


def first_open(rows: list[dict]) -> dict | None:
    return next((r for r in rows if r["status"] in ("check", "needs_unit")), None)


def question(row: dict) -> str:
    """The one question of a row, said to the client."""
    what = row.get("name") or row.get("client")
    ask = str(row.get("ask") or "уточните позицию")
    ask = ask[:1].lower() + ask[1:] if ask[:2] != ask[:2].upper() else ask
    return f"Позиция {row['n']} («{_short(what, 50)}»): {ask}".rstrip(".") + (
        "" if str(row.get("ask") or "").endswith("?") else "?")


def _short(s: Any, n: int) -> str:
    s = " ".join(str(s or "").split())
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def apply_answer(catalog: Any, row: dict, text: str) -> dict | None:
    """The client's answer to the open question of a «проверьте» or unit row, by code; None when the text is not an
    answer to it (the turn goes on as usual)."""
    t = " ".join((text or "").split())
    row_in = dict(row.get("in") or {})
    slot = row.get("slot")
    if slot in ("article", "variant") and row.get("options") == ["да", "нет"] and YES_RE.search(t):
        if row.get("offer_id") and row.get("total"):
            new = dict(row)
            new.update(status="exact", ask=None, slot=None, options=[])
            return new
        return None
    if slot == "quantity" and row.get("alt") and YES_RE.search(t):
        alt = row["alt"]
        new = resolve_row(catalog, {**row_in, "article": alt["article"]}, row["n"])
        return new if new["status"] != "not_found" else None
    if NO_RE.search(t) and slot in ("article", "variant", "quantity"):
        return None
    m = re.search(r"(?<![\w.])(\d{1,5})(?![\w.])", t)
    if slot in ("quantity", "unit_count") and m:
        row_in["quantity"] = int(m.group(1))
        um = QTY_UNIT_RE.search(t)
        if um:
            row_in["unit_word"] = um.group(2).lower()
        elif slot == "unit_count":
            # «3» after «Сколько администраторов нужно?»: the number counts the licence's own unit
            row_in["unit_word"] = row.get("unit_label") or None
        return _re_resolve(catalog, row, row_in)
    vals = row.get("_values") or []
    if slot and vals:
        low = t.lower()
        pick = None
        for v in vals:
            label = _value_label(slot, v).lower()
            if label and (label in low or (isinstance(v, str) and v.lower() in low)):
                pick = v
                break
        if pick is None and slot == "license_kind":
            pick = "renewal" if RENEW_RE.search(t) else ("new" if re.search(r"\bнов\w*", t, re.I) else None)
        if pick is None and slot == "term_months":
            pick = _term(t)
        if pick is not None:
            if slot in ("license_kind", "term_months", "org_type"):
                row_in[slot] = pick
            else:
                row_in["name"] = f"{row_in.get('name') or ''} {pick}".strip()
            return _re_resolve(catalog, row, row_in)
    return None


def _re_resolve(catalog: Any, row: dict, row_in: dict) -> dict:
    # the offer the row already found is the starting point: its article is exact
    if row.get("offer_id") and not row_in.get("article") and row.get("slot") in ("unit_count", "quantity"):
        row_in["article"] = row.get("article")
    new = resolve_row(catalog, row_in, row["n"])
    new["client"] = row.get("client") or new["client"]
    return new


# ---------------------------------------------------------------- the answer

def counts(rows: list[dict]) -> dict:
    c = {s: 0 for s in STATUSES}
    for r in rows:
        c[r["status"]] = c.get(r["status"], 0) + 1
    return c


def exact_total(rows: list[dict]) -> Decimal:
    return sum((Decimal(str(r["total"])) for r in rows if r["status"] == "exact" and r.get("total")), Decimal("0"))


def answer_text(rows: list[dict], overflow: list[str] | None = None) -> str:
    c = counts(rows)
    parts = [f"точно {c['exact']}"]
    if c["check"]:
        parts.append(f"проверьте {c['check']}")
    if c["needs_unit"]:
        parts.append(f"уточните единицу {c['needs_unit']}")
    if c["no_price"]:
        parts.append(f"цена по запросу {c['no_price']}")
    if c["not_found"]:
        parts.append(f"нет в каталоге {c['not_found']}")
    if c.get("unparsed"):
        parts.append(f"не разобрано {c['unparsed']}")  # wave 11, item 8: rows in = rows out
    text = f"Сверил {len(rows)} {_plural(len(rows), ('позицию', 'позиции', 'позиций'))}: " + ", ".join(parts) + "."
    if c["exact"]:
        text += f" Итого по точным позициям: {money(exact_total(rows))}."
    if overflow:
        text += (f" Ещё {len(overflow)} {_plural(len(overflow), ('позиция', 'позиции', 'позиций'))} после "
                 f"{MAX_ROWS}-й не разобрал: передал их менеджеру.")
    return text


def _plural(n: int, forms: tuple[str, str, str]) -> str:
    n10, n100 = n % 10, n % 100
    if n10 == 1 and n100 != 11:
        return forms[0]
    if 2 <= n10 <= 4 and not 12 <= n100 <= 14:
        return forms[1]
    return forms[2]


def quick_replies(rows: list[dict]) -> list[str]:
    c = counts(rows)
    out = []
    if c["exact"]:
        out.append(KP_BUTTON)
    if c["check"] or c["needs_unit"]:
        out.append(CLARIFY_BUTTON)
    if not out:  # the widget always shows its own operator button; a list with nothing to do offers it here too
        out.append(MANAGER_BUTTON)
    return out


def _qty_text(r: dict) -> str | None:
    q = r.get("quantity")
    if q in (None, ""):
        return None
    unit = (r.get("in") or {}).get("unit_word")
    if r.get("status") == "needs_unit" and unit:
        return f"{q} {unit} (не та единица)"  # the client's own unit, never «шт.» of the licence
    if r.get("price_unit") == "per_pack" and r.get("covers"):
        return f"{q} шт. (пакет на {r['covers']})"
    return f"{q} шт."


def table(rows: list[dict], overflow: list[str] | None = None) -> dict:
    """The table card of the widget. Every number is a string made by code."""
    out = []
    for r in rows:
        out.append({"n": r["n"], "client": _short(r.get("client"), CLIENT_CHARS), "status": r["status"],
                    "status_label": STATUS_LABELS[r["status"]], "name": r.get("name"), "article": r.get("article"),
                    "url": r.get("url"), "offer_id": r.get("offer_id"), "quantity": r.get("quantity"),
                    "qty_text": _qty_text(r), "unit_label": r.get("unit_label"),
                    "unit_price": r.get("unit_price"), "total": r.get("total") if r["status"] == "exact" else None,
                    "note": r.get("note"), "ask": r.get("ask") if r["status"] in ("check", "needs_unit") else None,
                    "suggestions": r.get("suggestions") or [], "hint": r.get("hint")})
    c = counts(rows)
    return {"kind": "spec_table", "rows": out, "counts": c, "n": len(rows),
            "exact_total": _s(exact_total(rows)) if c["exact"] else None,
            "exact_total_text": money(exact_total(rows)) if c["exact"] else None,
            "overflow": [_short(x, CLIENT_CHARS) for x in overflow or []]}


def context_text(state: dict) -> str:
    """The table for the model (no money: the server shows the numbers)."""
    lines = ["Клиент прислал список позиций; код сверил его с каталогом (таблица уже показана клиенту, цены и суммы "
             "в ней посчитал код; не пиши их). Строки:"]
    for r in state.get("rows") or []:
        what = f"{r.get('name')} (арт. {r.get('article')})" if r.get("name") else "не найдено"
        lines.append(f"{r['n']}) «{r.get('client')}» → {what}, {r.get('quantity') or '?'} шт., статус: "
                     f"{STATUS_LABELS[r['status']]}" + (f", вопрос: {r['ask']}" if r.get("ask") else ""))
    lines.append("Простые правки (добавить строку, убрать строку N, изменить количество) код делает сам. На другой "
                 "вопрос ответь коротко; КП на точные позиции делается по кнопке «Сделать КП на точные позиции».")
    return "\n".join(lines)


def not_in_kp(rows: list[dict], overflow: list[str] | None = None) -> str:
    """One line for the manager: the rows that did not go into the КП, by status."""
    parts = []
    for st in ("check", "needs_unit", "no_price", "not_found", "unparsed"):
        rs = [r for r in rows if r["status"] == st]
        if rs:
            parts.append(f"{STATUS_LABELS[st]}: " + "; ".join(
                f"№{r['n']} «{_short(r.get('client'), 50)}»" + (f" → {r['article']}" if r.get("article") else "")
                for r in rs))
    if overflow:
        parts.append(f"не разобрано (после {MAX_ROWS}-й): " + "; ".join(f"«{_short(x, 50)}»" for x in overflow))
    return ("Не вошли в КП: " + " | ".join(parts) + ".") if parts else ""


def manager_summary(state: dict) -> str:
    """Lines for the manager summary of a dialog that holds a checked list."""
    rows = state.get("rows") or []
    if not rows:
        return ""
    lines = ["Список клиента: " + answer_text(rows, state.get("overflow"))]
    left = not_in_kp(rows, state.get("overflow"))
    if left:
        lines.append(left.replace("Не вошли в КП", "Неточные позиции", 1))
    if state.get("free"):
        lines.append(f"Текст клиента вокруг списка: «{_short(state['free'], 300)}».")
    return "\n".join(lines)


def handoff_code(rows: list[dict], overflow: list[str] | None = None) -> str | None:
    """The hand-off code of the rows left out of the КП (None when nothing is left)."""
    left = {r["status"] for r in rows if r["status"] != "exact"}
    if not left and not overflow:
        return None
    if left == {"no_price"} and not overflow:
        return "no_price"
    if left == {"not_found"} and not overflow:
        return "not_in_catalog"
    return "low_confidence"


def kp_rows(catalog: Any, rows: list[dict]) -> list[dict]:
    """КП rows of the exact table rows, checked against the feed again (price) and summed in Decimal. Rows of the same
    offer are merged (one row, the quantities summed, priced again for the sum)."""
    merged: dict[str, dict] = {}
    order: list[str] = []
    for r in rows:
        if r["status"] != "exact" or not r.get("offer_id"):
            continue
        oid = str(r["offer_id"])
        if oid in merged:
            if r.get("price_unit") == "per_pack":
                merged[oid]["quantity"] += int(r["quantity"])
                merged[oid]["total"] = merged[oid]["price"] * merged[oid]["quantity"]
                continue
            want = int(merged[oid]["client_qty"]) + int(r.get("quantity") or 0)
            pr = _price(catalog, oid, want, None)
            if g(pr, "status") == "exact":
                merged[oid].update(quantity=int(g(pr, "quantity")), price=Decimal(str(g(pr, "unit_price"))),
                                   total=Decimal(str(g(pr, "total"))), client_qty=want, covers=g(pr, "covers"))
            continue
        off = _offer(catalog, oid)
        feed = _dec(g(off, "price"))
        price = Decimal(str(r["unit_price"]))
        if feed is None or feed != price:
            raise ValueError(f"{oid}: цена в каталоге изменилась, сверьте список заново")
        note = None
        if g(off, "price_unit") == "per_pack" and r.get("covers"):
            note = f"{int(r['quantity'])} шт. (пакет на {r['covers']})"
        merged[oid] = {"offer_id": oid, "article": g(off, "article") or f"ID Store {oid}",
                       "name": g(off, "display_name", "name"), "quantity": int(r["quantity"]), "price": price,
                       "total": Decimal(str(r["total"])), "covers": r.get("covers"), "note": note,
                       "client_qty": int(r.get("quantity") or 0)}
        order.append(oid)
    out = []
    cent = Decimal("0.01")
    for oid in order:
        m = merged[oid]
        if (m["price"] * m["quantity"]).quantize(cent) != Decimal(str(m["total"])).quantize(cent):
            raise ValueError(f"{oid}: сумма строки не равна цене × количество")
        out.append({k: v for k, v in m.items() if k != "client_qty"})
    return out


def store_state(rows: list[dict], overflow: list[str], free: str, pending: int | None = None) -> dict:
    """The dialog slot `spec` (JSON)."""
    return {"rows": [{k: v for k, v in r.items() if not k.startswith("_") or k == "_values"} for r in rows],
            "overflow": list(overflow or []), "free": free or "", "pending": pending}
