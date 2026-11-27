"""The 8 agent tools (SPEC section 5): JSON schemas and handlers over the ports.

Each handler returns compact JSON for the model (at most 8 lines or 12 offers) and records every
offer id, line id and source id it shows in the dialog's `Seen` set, so the checker can test the
final answer against what the tools really returned.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import re
import time
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

from app.agent.checker import Seen
from app.agent.policy import COUPON_PERCENT, HANDOFF_CODES, KB_MISS_RE, reason_code
from app.agent.ports import as_dict

MAX_LINES = 8
MAX_OFFERS = 12
MAX_CHARS = 6000
SLOT_KEYS = ("edition", "license_kind", "term_months", "org_type", "band")
CONSENT_RE = re.compile(r"\b(да|давай|согла|оформ|подготов|сдела|ок\b|ok\b|хорошо|кп\b|коммерческ\w*\s+предлож|выстав|"
                        r"берем|берём|устраива|сч[её]т\b|сч[её]т[аы]\b|yes\b|please\s+(?:prepare|send|make)|go\s+ahead|quote\b)",
                        re.IGNORECASE)
# a client who names a special organisation type; otherwise an org_type split defaults to a commercial organisation
ORG_SPECIAL_RE = re.compile(r"академ|образоват|учебн|школ|вуз\b|университет|институт|колледж|студент|госуд|бюджетн|"
                            r"муницип|некоммерч|\bнко\b|благотвор|education|academic|school|university|government|"
                            r"non-?profit|для\s+дома|домашн", re.IGNORECASE)
REESTR_URL = "https://reestr.digital.gov.ru/reestr/"
# the client's platform words (word boundaries: «альтернатива» is not «Альт», «машина» is not «mac»)
PLATFORM_WORD_RE = re.compile(r"(?<![\w-])(exchange|эксчейндж\w*|windows|виндовс\w*|linux|линукс\w*|astra|астр[аеуыо]\b|"
                              r"ред\s*ос|red\s*os|альт\s*линукс\w*|alt\s*linux|mac\s*os|macos|android|андроид\w*|"
                              r"ios|freebsd|аврор\w+)(?![\w-])", re.IGNORECASE)
PLATFORM_NORM = {"эксчейндж": "exchange", "виндовс": "windows", "линукс": "linux", "астр": "astra", "андроид": "android",
                 "аврор": "аврора", "альт": "alt linux"}
RENEW_ASK_RE = re.compile(r"продлени|продлить|продлева|renewal|prodlen|техподдержк|подписк\w*\s+на\s+обновлени",
                          re.IGNORECASE)
NOT_NEW_KINDS = {"renewal", "support", "upgrade", "crossgrade"}


def client_platforms(texts: list[str] | str) -> list[str]:
    """Platform words the client named («Exchange», «Windows», «Astra»), normalised for Catalog platform= args."""
    out: list[str] = []
    for t in ([texts] if isinstance(texts, str) else texts or []):
        for m in PLATFORM_WORD_RE.finditer(t or ""):
            w = m.group(1).lower().replace("ё", "е")
            w = next((v for k, v in PLATFORM_NORM.items() if w.startswith(k)), w)
            if w not in out:
                out.append(w)
    return out


def dialog_platforms(ctx: "ToolContext") -> list[str]:
    return client_platforms(client_answers(ctx))


UNIT_NUM_RE = re.compile(
    r"(?<![\w.,])(\d{1,6}|одн\w*|один|два|две|три|четыре|пять)\s+(?:[а-яёa-z-]+\s+){0,2}?"
    r"(администратор\w*|админ\w*|оператор\w*|техник\w*|компьютер\w*|пк\b|рабоч\w+\s+мест\w*|рабоч\w+\s+станц\w*|мест\w*|"
    r"пользовател\w*|сотрудник\w*|почтов\w+\s+ящик\w*|ящик\w*|сервер\w*|узл\w*|узел|устройств\w*|"
    r"сесси\w*|подключени\w*|ядер|ядр\w*|человек\w*|чел\b|вм\b|виртуальн\w+\s+машин\w*)", re.IGNORECASE)
# the count AFTER the unit word («админ у нас один», «компьютеров 60»): item 10c
UNIT_NUM_AFTER_RE = re.compile(
    r"(администратор\w*|админ\w*|оператор\w*|компьютер\w*|пк\b|пользовател\w*|сотрудник\w*|устройств\w*|"
    r"сесси\w*|подключени\w*)\s+(?:(?:у\s+нас|у\s+меня|всего|будет|будут|нужн\w*|примерно|около|—|-|:)\s+){0,2}"
    r"(\d{1,6}|одн(?:ого|а|о)?|один|два|две|три|четыре|пять)(?!\w|[.,]\d)", re.IGNORECASE)
# wave 11 (record 102967): «(электронная лицензия на одно рабочее место на 5 лет) - 2 шт»
LICENCE_OF_RE = re.compile(r"лиценз\w*\s+(?:\w+\s+){0,2}на\s*$|\(\s*на\s*$", re.IGNORECASE)
WORD_NUMS = {"один": 1, "два": 2, "две": 2, "три": 3, "четыре": 4, "пять": 5}
ADDON_NAME_RE = re.compile(r"\badditional\b|дополнительн|\badd-?on\b|коннектор|connector|plug-?in|плагин",
                           re.IGNORECASE)


ADDON_ASK_RE = re.compile(r"\badditional\b|дополнительн|\badd-?on\b|докуп|дозакуп|расшир\w* (?:лиценз|пакет)|"
                          r"ещё \d+|еще \d+|больше устройств|пакет\w* устройств|managed devices|управляем\w* устройств",
                          re.IGNORECASE)


def addon_not_asked(name: str, ctx: "ToolContext") -> bool:
    """The offer is an add-on of a base licence («Additional Managed Devices (bundle of 100)», «Additional Concurrent
    connection») and the client never asked for add-ons or more devices (wave 9, j-102770)."""
    return bool(ADDON_NAME_RE.search(name or "")) and not ADDON_ASK_RE.search(" ".join(client_answers(ctx)))


def unit_kind_of(word: str | None) -> str | None:
    """The licence unit a client word names («ПК» → workstation, «администратора» → admin), else None."""
    if not word:
        return None
    try:
        from app.catalog.units import unit_from_text  # noqa: PLC0415  (module A, read only)
    except Exception:  # noqa: BLE001
        return None
    w = word.lower()
    if re.match(r"админ", w):
        return "admin"
    if re.fullmatch(r"мест\w*", w):
        return "workstation"
    if re.match(r"подключени", w):
        return "session"
    if re.match(r"человек|чел$", w):
        return "user"
    if re.match(r"сервер", w):
        return "server"
    if re.match(r"ядр|ядер", w):
        return "core"
    if re.match(r"вм$|виртуальн", w):
        return "vm"  # wave 14: «до 10 ВМ» counts virtual machines, no licence unit of the feed
    return unit_from_text(w)


def client_units(texts: list[str] | str) -> list[tuple[int, str, str]]:
    """(count, word, unit kind) the client named: «1 администратор», «до 60 компьютеров», «25 пользователей».
    Newest message first."""
    out: list[tuple[int, str, str]] = []
    for t in reversed([texts] if isinstance(texts, str) else list(texts or [])):
        for m in UNIT_NUM_RE.finditer(t or ""):
            raw = m.group(1).lower()
            if (raw.startswith("одн") or raw == "1") and LICENCE_OF_RE.search(t[max(0, m.start() - 30):m.start()]):
                continue  # «лицензия на одно рабочее место» describes the licence, it is not the client's count
            n = int(raw) if raw.isdigit() else (1 if raw.startswith("одн") else WORD_NUMS.get(raw))
            kind = unit_kind_of(m.group(2))
            if n and kind:
                out.append((n, m.group(2).lower(), kind))
        for m in UNIT_NUM_AFTER_RE.finditer(t or ""):
            raw = m.group(2).lower()
            n = int(raw) if raw.isdigit() else (1 if raw.startswith("одн") or raw == "один" else WORD_NUMS.get(raw))
            kind = unit_kind_of(m.group(1))
            if n and kind and not any(k == kind for _, _, k in out):
                out.append((n, m.group(1).lower(), kind))
    return out


_WS_GROUP = ("workstation", "device", "node")
# a licence that counts PCs AND servers together: «для ПК, мобильных устройств и файловых серверов» (KSOS), a count
# of nodes (Kaspersky «по количеству узлов»: a node is any protected device, a file server included)
_COVERS_SERVERS_RE = re.compile(r"(?:пк|устройств|рабоч\w* станц|компьютер)[^.;]{0,60}сервер|сервер\w*[^.;]{0,40}"
                                r"(?:пк|рабоч\w* станц)|\bузл|\bузел|\bnodes?\b", re.IGNORECASE)


_COUNT_RE = re.compile(r"(?<![\w.,])(\d{1,5})\s*(?:шт\w*|штук\w*|лиценз\w*|копи\w*|pcs)(?![\w])|"
                       r"(?<![\w.,])(?<!на )(\d{1,5})\s+мест\w*", re.IGNORECASE)
_NAME_TOK_RE = re.compile(r"[A-Za-zА-Яа-яЁё][A-Za-zА-Яа-яЁё0-9]+")
_GENERIC_NAME = {"лицензия", "лицензии", "лицензий", "годовая", "бессрочная", "электронная", "рабочем", "месте",
                 "одном", "защита", "постоянная", "версия", "для", "код", "безопасности", "скзи", "новая", "базовая"}


def _name_keys(name: str) -> set[str]:
    return {t.lower()[:6] for t in _NAME_TOK_RE.findall(name or "") if len(t) >= 3
            and t.lower() not in _GENERIC_NAME}


def count_for_offer(text: str, name: str) -> int | None:
    """Wave 12 (R04b batch 3, item M): the client's count of THIS product in one message. The message is cut into
    clauses (newline, «;», «,»); the count «N шт / штук / лицензий / мест» of the clause that names the product wins
    («7 шт Secret Net …, КриптоПро … 8 шт» → 8 for КриптоПро). One count in a clause with no product name («…, 3
    штуки») belongs to the one product of the message. «на 1 место» is the licence unit, never the count."""
    t = text or ""
    keys = _name_keys(name)
    clauses = [c for c in re.split(r"[\n;,]+", t) if c.strip()]
    named, bare = [], []
    for c in clauses:
        counts = [int(m.group(1) or m.group(2)) for m in _COUNT_RE.finditer(c)]
        toks = {x.lower()[:6] for x in _NAME_TOK_RE.findall(c)}
        hits = len(keys & toks)
        if counts and hits:
            named.append((hits, counts[-1]))
        elif counts and not re.search(r"[A-Za-z]{3,}|[А-ЯЁ][а-яё]{3,}", c):
            bare.extend(counts)
    if named:
        return max(named)[1]
    other_counts = sum(1 for c in clauses if _COUNT_RE.search(c))
    if len(bare) == 1 and other_counts == 1 and any(keys & {x.lower()[:6] for x in _NAME_TOK_RE.findall(c)}
                                                    for c in clauses):
        return bare[0]
    return None


def client_counts(texts: list[str] | str) -> dict[str, int]:
    """Wave 12 (R04b item 3): the client's count per unit kind, as stated: «10 ПК и 1 файловый сервер» →
    {workstation: 10, server: 1}. The newest count of a kind wins. PCs, computers and devices are one kind."""
    out: dict[str, int] = {}
    for n, _w, k in client_units(texts):
        key = "workstation" if k in _WS_GROUP else k
        out.setdefault(key, n)
    return out


def covers_servers(offer: dict) -> bool:
    """True when one licence of the offer counts a PC and a server alike (the client's counts are summed)."""
    kind = str(g(offer, "unit_kind", default="") or "")
    if kind == "node":
        return True
    if kind not in ("workstation", "device"):
        return False
    return bool(_COVERS_SERVERS_RE.search(str(g(offer, "display_name", "name", default="") or "")))


# a bare total with no unit word after it: «Нужно на 50.», «нужно на 50, у нас …» (never «нужно на 22 ПК + 2 сервера»)
_STATED_TOTAL_RE = re.compile(r"нужн\w*\s+(?:на\s+)?(\d{1,5})(?=\s*(?:[.;!?\n]|,\s|$))", re.IGNORECASE)


def seat_quantity(texts: list[str] | str) -> int | None:
    """Wave 17 (item 0): the client's own total of seats when it equals his count of PCs: «на 50 сотрудников» + «50
    рабочих станций, 1 почтовый сервер, 1 файловый сервер» → 50, or «Нужно на 50». The node / PC licence then counts
    50: the servers he lists are not added to the total he named. None when he named no such total."""
    tl = [texts] if isinstance(texts, str) else list(texts or [])
    c = client_counts(tl)
    ws = c.get("workstation")
    totals = {int(m.group(1)) for t in tl for m in _STATED_TOTAL_RE.finditer(t or "")}
    if c.get("user"):
        totals.add(c["user"])
    if ws:
        return ws if ws in totals else None
    return next(iter(totals)) if len(totals) == 1 else None


def client_number_set(texts: list[str]) -> set[str]:
    """Every number the client wrote, plus the sum of his counts of PCs and servers («22 ПК + 2 сервера» → 24)."""
    nums = {str(int(x)) for t in texts for x in re.findall(r"\d+", t or "")}
    c = client_counts(texts)
    if c.get("workstation") and c.get("server"):
        nums.add(str(c["workstation"] + c["server"]))
    return nums


def same_unit(a: str | None, b: str | None) -> bool:
    try:
        from app.catalog.units import same_unit as _same  # noqa: PLC0415
    except Exception:  # noqa: BLE001
        return a == b
    return _same(a, b)


CANON_UNIT_WORD = {"session": "одновременных подключений", "admin": "администраторов", "server": "количество серверов",
                   "core": "ядер"}


def quantity_unit(ctx: "ToolContext", qty: Any) -> str | None:
    """The client's own unit word for the quantity `qty` («ПК», «пользователей»), or None."""
    try:
        q = int(qty)
    except (TypeError, ValueError):
        return None
    hit = next(((w, k) for n, w, k in client_units(client_answers(ctx)) if n == q), None)
    if hit is None:
        return None
    # wave 11 (rp11-100993): «10 одновременных подключений» → the word «подключений» alone is not read as a session by
    # the catalog; the canonical word of the kind is passed
    return CANON_UNIT_WORD.get(hit[1], hit[0])


def unit_quantity(ctx: "ToolContext", offer: dict, qty: Any) -> tuple[int | None, bool]:
    """The quantity of THIS offer's licence unit for the client's number (item 1, wave 8).

    Returns (quantity, ask): the client's count of the same unit when he named one («1 администратор» for an
    administrator licence), else 1 with ask=True when the offer counts an administrator seat or a session and the
    client's number counts another unit (PCs). (qty, False) when the units agree or are not known."""
    kind = str(g(offer, "unit_kind", default="") or "")
    try:
        q = int(qty) if qty not in (None, "") else None
    except (TypeError, ValueError):
        q = None
    if not kind or not q:
        return q, False
    if g(offer, "price_unit") != "per_pack":
        own = count_for_offer(ctx.client_text or "", str(g(offer, "display_name", "name", default="") or ""))
        if own:
            fq = next((k for n, _, k in client_units(ctx.client_text or "") if n == own), None)
            if (own > 1 and fq in ("core", "server", "vm") and kind in ("workstation", "device", "node", "user",
                                                                       "mailbox", "piece")
                    and not (fq == "server" and covers_servers(offer))):
                return 1, True  # wave 14: «usergate 16 ядер» is a count of cores, not of this licence's unit
            return own, False  # wave 12 (item M): the count the client wrote next to this product
    units = client_units(client_answers(ctx))
    counts = client_counts(client_answers(ctx))
    if kind in _WS_GROUP and counts.get("workstation") and counts.get("server"):
        # wave 12 (R04b item 3): the client's counts are kept as stated; a licence that covers PCs and servers counts
        # their sum, a PC-only licence counts the PCs (the servers need their own licence)
        # wave 17 (item 0): the client's own total equal to his PCs («на 50 сотрудников», «нужно на 50») wins
        if covers_servers(offer) and seat_quantity(client_answers(ctx)) != counts["workstation"]:
            return counts["workstation"] + counts["server"], False
        return counts["workstation"], False
    if kind == "unknown":
        # the unit is not known and the client counted people: never × his number (wave 11, «Notion на 20 человек»)
        from_q = next((k for n, _, k in units if n == q), None)
        return (1, True) if from_q == "user" and q > 1 else (q, False)
    same = next((n for n, _, k in units if same_unit(k, kind)), None)
    if same is not None:
        return same, False
    from_q = next((k for n, _, k in units if n == q), None)
    # wave 14 (R05 item 2): the client's count of cores, servers or VMs («16 ядер», «до 10 ВМ») is never the quantity of
    # a licence that counts PCs, users, mailboxes or pieces; the price of ONE and the catalog's question instead.
    # (A per-node licence counts a server too: «3 файловых сервера» stays for it.)
    if (q > 1 and from_q in ("core", "server", "vm") and kind in ("workstation", "device", "node", "user", "mailbox",
                                                                "piece")
            and not (from_q == "server" and covers_servers(offer))):
        return 1, True
    if kind in ("admin", "session") and (from_q is None or not same_unit(from_q, kind)) and q > 1:
        return 1, True
    # a server, core or site licence and the client counted people or computers, or gave a bare number («клиентских
    # лицензий (20)»): never × his number (wave 11, record 102605)
    if kind in ("server", "core", "organization") and (from_q is None or not same_unit(from_q, kind)) and q > 1:
        return 1, True
    return q, False


def client_type(ctx: "ToolContext") -> str | None:
    """«Физлицо» for a private person, «НКО» for a non-profit; None = not said (the catalog then keeps any)."""
    lf = str(ctx.slot_updates.get("legal_form") or ctx.dialog_slots.get("legal_form") or "").lower()
    if "физ" in lf or "частн" in lf or "самозан" in lf:
        return "Физлицо"
    if "юр" in lf or "ип" == lf.strip():
        return "Юрлицо"
    org = str(ctx.slot_updates.get("org_type") or ctx.dialog_slots.get("org_type") or "")
    return "НКО" if org == "nonprofit" else None


def wants_renewal(ctx: "ToolContext") -> bool:
    return any(RENEW_ASK_RE.search(t) for t in client_answers(ctx))


def _kw_ok(fn: Any, name: str) -> bool:
    import inspect  # noqa: PLC0415
    try:
        ps = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return name in ps or any(p.kind == p.VAR_KEYWORD for p in ps.values())


def _str_schema(desc: str) -> dict:
    return {"type": "string", "description": desc}


SLOTS_SCHEMA = {
    "type": "object",
    "description": "Известные параметры выбора. Только значения из ответа клиента или из dimensions.",
    "properties": {
        "edition": _str_schema("редакция, как в dimensions"),
        "license_kind": {"type": "string", "enum": ["new", "renewal", "upgrade", "crossgrade", "support",
                                                    "subscription", "other"]},
        "term_months": {"type": "integer", "description": "срок в месяцах, 0 = бессрочная"},
        "org_type": {"type": "string", "enum": ["commercial", "academic", "government", "nonprofit", "home"]},
    },
}

TOOL_SCHEMAS: list[dict] = [
    {"type": "function", "function": {
        "name": "catalog_search",
        "description": "Найти продуктовые линейки в каталоге магазина по названию, вендору или категории. "
                       "Для потребности клиента (например «защитить почту») передай category_ids из карты потребностей.",
        "parameters": {"type": "object", "properties": {
            "query": _str_schema("слова поиска: название, вендор или тип продукта"),
            "category_ids": {"type": "array", "items": {"type": "integer"}},
            "vendor": _str_schema("вендор"),
            "russian_only": {"type": "boolean"},
            "priced_only": {"type": "boolean"},
            "quantity": {"type": "integer", "minimum": 1,
                         "description": "число мест, узлов или штук клиента: линейки, что его покрывают, идут первыми"},
        }}}},
    {"type": "function", "function": {
        "name": "lookup_list",
        "description": "Проверить позиции клиента: артикулы (можно с *), id предложений, ссылки на магазин, названия. "
                       "Для каждой позиции передай quantity (и slots, если клиент их назвал): код сам посчитает цену "
                       "точных позиций. Для списка из нескольких позиций — ОДИН вызов со всеми позициями.",
        "parameters": {"type": "object", "properties": {
            "items": {"type": "array", "maxItems": 20, "items": {"anyOf": [
                {"type": "string"},
                {"type": "object", "properties": {
                    "code": _str_schema("артикул, ссылка или название"),
                    "quantity": {"type": "integer", "minimum": 1},
                    "slots": SLOTS_SCHEMA}, "required": ["code"]}]}}},
            "required": ["items"]}}},
    {"type": "function", "function": {
        "name": "line_variants",
        "description": "Какие редакции, типы лицензии, сроки, типы организации и диапазоны есть у линейки "
                       "после учёта известных параметров; open_slots = что ещё нужно спросить. "
                       "Не вызывай после pick_offer со статусом exact.",
        "parameters": {"type": "object", "properties": {
            "line_id": _str_schema("line_id из catalog_search"), "slots": SLOTS_SCHEMA}, "required": ["line_id"]}}},
    {"type": "function", "function": {
        "name": "pick_offer",
        "description": "Выбрать точное предложение линейки для количества и параметров. Код считает цену за единицу "
                       "и сумму. status: exact | ambiguous (спроси split_slot) | no_match (см. nearest) | no_price. "
                       "Несколько сроков или редакций — несколько вызовов сразу. Не повторяй вызов, вернувший ambiguous.",
        "parameters": {"type": "object", "properties": {
            "line_id": _str_schema("line_id"), "quantity": {"type": "integer", "minimum": 1},
            "slots": SLOTS_SCHEMA}, "required": ["line_id"]}}},
    {"type": "function", "function": {
        "name": "price_offer",
        "description": "Посчитать цену одного точного предложения (offer_id) на количество. Нужен при смене "
                       "количества и для позиций из lookup_list. status: exact | no_price | quantity_out_of_band.",
        "parameters": {"type": "object", "properties": {
            "offer_id": _str_schema("offer_id"), "quantity": {"type": "integer", "minimum": 1}},
            "required": ["offer_id"]}}},
    {"type": "function", "function": {
        "name": "need_variants",
        "description": "Для потребности клиента (не знает продукт): 2 варианта разных вендоров или уровней, "
                       "уже с ценой на количество. category_ids из карты потребностей; в query — слова клиента "
                       "об инфраструктуре (например Exchange, Windows).",
        "parameters": {"type": "object", "properties": {
            "category_ids": {"type": "array", "items": {"type": "integer"}},
            "quantity": {"type": "integer", "minimum": 1},
            "query": _str_schema("слова клиента об окружении и задаче"),
            "slots": SLOTS_SCHEMA}, "required": ["category_ids"]}}},
    {"type": "function", "function": {
        "name": "find_analogs",
        "description": "Аналоги линейки в той же категории, с признаком российского ПО и его источником.",
        "parameters": {"type": "object", "properties": {
            "line_id": _str_schema("line_id"), "russian_only": {"type": "boolean"}}, "required": ["line_id"]}}},
    {"type": "function", "function": {
        "name": "kb_search",
        "description": "База знаний магазина: заказ, оплата, доставка ключей, документы, НДС, продление, госзакупки.",
        "parameters": {"type": "object", "properties": {"query": _str_schema("вопрос клиента")},
                       "required": ["query"]}}},
    {"type": "function", "function": {
        "name": "kp_draft",
        "description": "Черновик КП для проверки менеджером. ТОЛЬКО после явного согласия клиента. "
                       "Передай только offer_id позиций, которые уже посчитаны (pick_offer, price_offer, need_variants "
                       "или lookup_list со статусом exact). Количество и суммы берёт сервер. Сменить количество — "
                       "сначала price_offer.",
        "parameters": {"type": "object", "properties": {
            "items": {"type": "array", "items": {"type": "string"}, "description": "offer_id позиций"},
            "client": _str_schema("название организации клиента, если он его дал")}, "required": ["items"]}}},
    {"type": "function", "function": {
        "name": "product_page",
        "description": "Карточка товара на Store: срок и способ доставки этой позиции, как она лицензируется "
                       "(вкладка «Правила лицензирования»), системные требования, кто может купить (юрлица / "
                       "физлица). Для вопросов, на которые каталог не отвечает. НИКОГДА не для цен: цены — только "
                       "из каталога. Цитируй текст карточки как есть, с источником.",
        "parameters": {"type": "object", "properties": {
            "offer_id": _str_schema("offer_id позиции из результатов инструментов"),
            "url": _str_schema("или ссылка store.softline.ru на товар (страница клиента)"),
            "question": _str_schema("вопрос клиента о товаре")}, "required": ["question"]}}},
    {"type": "function", "function": {
        "name": "handoff",
        "description": "Передать диалог менеджеру ТОЛЬКО по правилам магазина: нет цены, нет в каталоге, тендер или "
                       "госзакупка, дополнительные документы, скидка больше 5 % или цена за объём, клиент просит "
                       "человека. Пробел в базе знаний — не причина (поставь confidence=low).",
        "parameters": {"type": "object", "properties": {
            "reason": _str_schema("короткая причина"),
            "code": {"type": "string", "enum": ["no_price", "not_in_catalog", "special_terms", "tender", "documents",
                                                "client_request"], "description": "код причины"},
            "summary": _str_schema("сводка для менеджера: что хочет клиент, что уже подобрано, открытый вопрос")},
            "required": ["reason", "summary"]}}},
]

TOOL_NAMES = [t["function"]["name"] for t in TOOL_SCHEMAS]


@dataclass
class ToolContext:
    catalog: Any
    kb: Any
    kp_builder: Any
    store: Any
    dialog_id: str
    seen: Seen
    picks: dict
    client_text: str = ""
    slot_updates: dict = field(default_factory=dict)
    kp_url: str | None = None
    handoff: dict | None = None
    dialog_slots: dict = field(default_factory=dict)
    # per-turn facts that the loop's guards read
    absent: list = field(default_factory=list)        # client values that a tool reported as absent
    list_items: list = field(default_factory=list)    # lookup_list statuses of this turn
    list_cards: list = field(default_factory=list)    # offer ids that lookup_list priced or found
    bad_calls: set = field(default_factory=set)       # pick_offer keys that returned ambiguous / no_match
    n_bad: int = 0
    exact_lines: set = field(default_factory=set)     # lines with an exact pick in this turn
    split: dict | None = None                         # last ambiguous split {slot, values}
    variant_ids: list = field(default_factory=list)   # need_variants offer ids of this turn
    variant_pair: list = field(default_factory=list)  # wave 17: the two top single priced variants, in the code's order
    statuses: list = field(default_factory=list)      # statuses of priced results of this turn
    absent_families: set = field(default_factory=set) # family (or line) ids where a client value is absent
    kp_offer_ids: list = field(default_factory=list)  # rows of the КП built in this turn
    absent_vendors: set = field(default_factory=set)
    analog_cards: list = field(default_factory=list)
    list_lines: set = field(default_factory=set)      # lines of the offers that lookup_list matched for the client
    qty_args: set = field(default_factory=set)        # every quantity the model passed to a tool in this turn  # default picks of priced analog lines (find_analogs)  # vendors of those families
    over_band: dict | None = None                     # {quantity, max}: the quantity is above the largest band
    tools_used: list = field(default_factory=list)
    # confidence signals of this turn
    search_empty: int = 0                             # catalog_search calls that returned no line
    second_lines: list | None = None                  # wave 16: priced lines of the client's other product words
    search_queries: list = field(default_factory=list)  # wave 16: catalog_search queries of this turn
    kb_miss: bool = False                             # kb_search found nothing
    kb_found: bool = False                            # kb_search found an entry or a page quote
    pages: Any = None                                 # app.agent.pagetool.PageReader, or None
    page_miss: bool = False                           # product_page: the card did not open in time
    newer_found: bool = False                         # catalog_search: the named version has no priced new licence
    platform_unknown: set = field(default_factory=set)  # card offers with no platform data while the client named one
    consent: bool = False                             # code resolved the client's choice of a variant (app/agent/choice.py)
    # wave 8: the catalog contract
    unit_ask: dict | None = None                      # {offer_id, question, label}: the licence counts another unit
    edition_absent: dict | None = None                # {word, closest, line_id}: the client's edition is not in the feed
    suggestions: dict = field(default_factory=dict)   # article not found -> close real articles
    mismatch: dict = field(default_factory=dict)      # offer id -> what of the request the offer does not fit
    bundles: list = field(default_factory=list)       # [{ids, total, covers}] two cards that together cover the need
    range_note: str | None = None                     # «130-150 priced at the upper bound»
    turn_exact: list = field(default_factory=list)    # exact picks (not hints) of this turn, in order
    only_one: str | None = None                       # the one product that covers every need of the client
    cover_needs: dict = field(default_factory=dict)   # offer id -> the client's needs it covers (need_variants)
    missing_needs: dict = field(default_factory=dict)  # offer id -> the client's needs it does not cover (compare)


@dataclass
class ToolResult:
    content: str
    summary: str
    ms: int = 0
    ok: bool = True


class ToolArgError(ValueError):
    pass


def g(d: dict, *names: str, default: Any = None) -> Any:
    for n in names:
        if isinstance(d, dict) and d.get(n) is not None:
            return d[n]
    return default


def _num(x: Any) -> Any:
    if x is None:
        return None
    try:
        v = Decimal(str(x))
    except InvalidOperation:
        return None
    if v == 0:
        return None
    return int(v) if v == v.to_integral() else float(v)


def _dec_str(x: Any) -> str | None:
    if x is None:
        return None
    v = Decimal(str(x))
    return str(v.quantize(Decimal(1))) if v == v.to_integral() else str(v.quantize(Decimal("0.01")))


def _clean_slots(slots: Any) -> dict:
    if not isinstance(slots, dict):
        return {}
    out = {}
    for k in SLOT_KEYS:
        v = slots.get(k)
        if v is None or v == "":
            continue
        if k == "term_months":
            try:
                v = int(v)
            except (TypeError, ValueError):
                continue
        out[k] = v
    return out


REG_NO_RE = re.compile(r"(?:запис\w*|№)\s*№?\s*(\d[\d/.-]*)", re.IGNORECASE)
RUSSIAN_VENDOR_TEXT = "российский вендор (по данным каталога)"


def registry_no(d: dict) -> str | None:
    """The registry number of the Russian software registry from the feed: the field registry_number (or
    russian_registry_no), else «Запись № N» inside the catalog source text. None when the feed has no number."""
    for k in ("registry_number", "russian_registry_no"):
        v = d.get(k) if isinstance(d, dict) else None
        if v not in (None, ""):
            return str(v).strip()
    src = str((d or {}).get("russian_source") or "")
    m = REG_NO_RE.search(src) if "реестр" in src.lower() else None
    return m.group(1).rstrip(".") if m else None


def russian_label(d: dict) -> str:
    """«в реестре …» only with a registry number from the feed; otherwise «российский вендор» (wave 7, item 18)."""
    reg = registry_no(d)
    return f"реестр российского ПО, запись № {reg}" if reg else RUSSIAN_VENDOR_TEXT


def _line(raw: Any, ctx: ToolContext) -> dict:
    d = as_dict(raw)
    lid = str(g(d, "line_id", "id"))
    title = g(d, "title", "name", default="")
    vendor = g(d, "vendor", default="")
    ctx.seen.add_line(lid, title, vendor)
    ctx.seen.add_words(g(d, "category_path", "category"))
    out = {"line_id": lid, "title": title, "vendor": vendor,
           "category": g(d, "category_path", "category"), "category_id": g(d, "category_id"),
           "offers": g(d, "n_offers"), "priced": g(d, "n_priced"), "price_from": _num(g(d, "price_min")),
           "russian": bool(g(d, "is_russian", default=False))}
    if out["russian"]:
        reg = registry_no(d)
        src_title = russian_label(d)
        if reg:
            out["registry_no"] = str(reg)
        sid = f"ru:{lid}"
        m = re.search(r"https?://[^\s)»]+", src_title)
        url = g(d, "russian_url", "source_url") or (m.group(0) if m else REESTR_URL)
        ctx.seen.add_source(sid, f"{title}: {src_title}", url)
        out["russian_source"] = src_title
        out["source_id"] = sid
    if g(d, "need", "need_title"):
        out["need"] = g(d, "need", "need_title")
    if g(d, "fits_quantity") is not None:
        out["fits_quantity"] = bool(d["fits_quantity"])
    if g(d, "matched_offer_ids"):
        out["matched_offer_ids"] = [str(x) for x in d["matched_offer_ids"]][:4]
    if g(d, "note"):
        out["note"] = d["note"]
    if d.get("n_priced") and d.get("n_priced_new") == 0:
        out["new_buyer"] = False  # only renewals or support: never an offer for a new buyer
    if g(d, "why"):
        out["why"] = d["why"]
    # catalog contract of wave 8: add-ons, an absent edition and the licence unit of the line
    if d.get("is_addon"):
        out["is_addon"] = True
        if d.get("addon_of"):
            out["addon_of"] = d["addon_of"]
    if d.get("edition_absent"):
        out["edition_absent"] = d["edition_absent"]
        out["closest"] = d.get("closest")
    if d.get("unit_kind") and d.get("unit_kind") != "unknown" and g(d, "unit_source") == "param":
        # wave 11: a line's unit is the majority of its offers (r-102718: «CSP 5.0 продаётся за сервер» while the
        # line holds per-workstation offers): the model sees a line unit only when the feed params say it
        out["unit_kind"], out["unit_label"] = d["unit_kind"], d.get("unit_label")
    return {k: v for k, v in out.items() if v is not None}


EDITION_COGNATES = {"business": "бизнес", "standard": "стандарт", "professional": "профессион",
                    "enterprise": "корпорат", "home": "домашн", "advanced": "расширен", "start": "старт",
                    "premium": "премиум"}


LINE_WORD_STEMS = {**EDITION_COGNATES, "select": "стандарт", "total": "total", "cloud": "cloud",
                   "small": "small office", "office": "office"}


def cognate_line(lines: list[dict], query: str, ea: dict) -> dict | None:
    """Wave 17 (R06 item 5): the line of the absent edition's vendor whose title holds every English line word of the
    client in Russian («Business» → «бизнес», «Standard» → «стандарт»), or None."""
    words = [w for w in re.findall(r"[a-z]+", (query or "").lower()) if w in LINE_WORD_STEMS]
    if not words:
        return None
    vendor = str(ea.get("vendor") or "")
    for ln in lines:
        title = str(ln.get("title") or "").lower().replace("ё", "е")
        if vendor and str(ln.get("vendor") or "") != vendor:
            continue
        if all(LINE_WORD_STEMS[w] in title or w in title for w in words):
            return ln
    return None


def unit_said(d: Any) -> bool:
    """Wave 11, item 6: the licence unit is a fact for the client only when the feed says it (a param or the offer's own
    name). A vendor rule, the line's majority or a guess is not shown to the model and never stated."""
    src = g(d, "unit_source")
    return src in (None, "", "param", "name")


def unnamed_addon(line: dict) -> bool:
    """An add-on line that the client did not name (the catalog notes it as «…, не сам продукт»)."""
    return bool(line.get("is_addon")) and "не сам продукт" in str(line.get("note") or "")


def _offer(raw: Any, ctx: ToolContext) -> dict | None:
    if raw is None:
        return None
    d = as_dict(raw)
    oid = str(g(d, "offer_id", "id"))
    name = g(d, "display_name", "name", default="")
    band = (g(d, "band_from"), g(d, "band_to"))
    qty = (g(d, "qty_min"), g(d, "qty_max"))
    ctx.seen.add_offer(oid, name=name, article=g(d, "article", "vendor_code"),
                       band=tuple(x for x in band + qty if x is not None))
    url = g(d, "url", "shop_url")
    ctx.seen.add_source(f"offer:{oid}", name, url)
    if g(d, "edition"):
        ctx.seen.add_edition(str(g(d, "edition")))
    out = {"offer_id": oid, "name": name, "edition": g(d, "edition"), "license_kind": g(d, "license_kind"),
           "term_months": g(d, "term_months"), "org_type": g(d, "org_type"),
           "band": _range(*band), "qty": _range(*qty),
           "price": _num(g(d, "price")), "price_unit": g(d, "price_unit"),
           "available": g(d, "available"), "source_id": f"offer:{oid}",
           "buyer": g(d, "buyer"), "buyer_note": g(d, "buyer_note"), "fuzzy": g(d, "fuzzy")}
    if d.get("unit_kind") and d.get("unit_kind") != "unknown" and unit_said(d):
        out["unit_kind"], out["unit_label"] = d["unit_kind"], d.get("unit_label")
    if d.get("client_types"):
        out["client_types"] = list(d["client_types"])
    if out["price"] is None:
        out["price"] = "по запросу"
    return {k: v for k, v in out.items() if v is not None}


def _dump(data: dict) -> str:
    s = json.dumps(data, ensure_ascii=False, default=str)
    while len(s) > MAX_CHARS:
        for key in ("offers", "lines", "items", "entries"):
            if isinstance(data.get(key), list) and len(data[key]) > 1:
                data[key] = data[key][: max(1, len(data[key]) // 2)]
                data["truncated"] = True
                break
        else:
            return s[:MAX_CHARS]
        s = json.dumps(data, ensure_ascii=False, default=str)
    return s


# handlers: (args, ctx) -> (data for the model, short summary for the trace)

def _covers_query(title: str, query: str) -> bool:
    """Every number and version token of the query is in the line title («windows 10 pro» vs «Windows 11 Pro»)."""
    nums = re.findall(r"\d+(?:[.,]\d+)?", query or "")
    return all(re.search(r"(?<![\d.,])" + re.escape(n) + r"(?![\d])", title or "") for n in nums)


SEARCH_CAP_HINT = ("Этот продукт уже искали двумя запросами: в каталоге его нет. Не ищи снова: скажи клиенту, что "
                   "такого продукта в каталоге нет, и передай менеджеру (handoff, code not_in_catalog).")


_TRANSLIT = str.maketrans({"а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ж": "zh", "з": "z", "и": "i",
                           "й": "i", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s",
                           "т": "t", "у": "u", "ф": "f", "х": "h", "ц": "c", "ч": "ch", "ш": "sh", "щ": "sh", "ъ": "",
                           "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya"})


def _search_loop(prev: list, query: str) -> bool:
    """Two searches of this turn already shared a product word with this query (a rewording loop)."""
    def words(q: str) -> set:  # in Latin letters, so «ИТмен» and «ITмен» are one word
        q = q.lower().replace("ё", "е").translate(_TRANSLIT)
        return {w[:4] for w in re.findall(r"[a-z0-9]{3,}", q)}
    now = words(query)
    return sum(1 for p in prev if words(p) & now) >= 2 or len(prev) >= 3


def _catalog_search(a: dict, ctx: ToolContext) -> tuple[dict, str]:
    query = (a.get("query") or "").strip() or None
    if query and _search_loop(ctx.search_queries, query):
        # wave 16 (R06 R7): a third rewording of the same product word (ИТмен, ITмен): the catalog does not hold it
        raise ToolArgError(SEARCH_CAP_HINT)
    if query:
        ctx.search_queries.append(query)
    cats = [int(c) for c in a.get("category_ids") or [] if str(c).lstrip("-").isdigit()] or None
    qty = _qty_arg(a)
    kw = dict(category_ids=cats, vendor=a.get("vendor") or None, russian_only=bool(a.get("russian_only")),
              priced_only=bool(a.get("priced_only")), limit=MAX_LINES)
    plats = dialog_platforms(ctx)
    if plats and _kw_ok(ctx.catalog.search_lines, "platform"):
        kw["platform"] = plats  # a line whose platforms are known and none is the client's never comes first
    hits = None
    if qty:
        try:  # search_lines(quantity=) ranks the lines that cover the quantity first (catalog wave 3)
            hits = ctx.catalog.search_lines(query, quantity=qty, **kw)
        except TypeError:
            hits = None
    if hits is None:
        hits = ctx.catalog.search_lines(query, **kw)
    pairs = [(h, _line(h, ctx)) for h in hits]
    if any(not unnamed_addon(ln) for _, ln in pairs):
        pairs = [(h, ln) for h, ln in pairs if not unnamed_addon(ln)]  # add-ons only when the client names them
    hits, lines = [h for h, _ in pairs], [ln for _, ln in pairs][:MAX_LINES]
    data: dict = {"lines": lines}
    ea = next((ln for ln in lines if ln.get("edition_absent")), None)
    stem = EDITION_COGNATES.get(str((ea or {}).get("edition_absent") or "").lower())
    if ea and stem and stem in str(ea.get("closest") or ea.get("title") or "").lower():
        ea = None  # «Business» of «Kaspersky … для бизнеса»: the edition is there in Russian
    if ea and stem:
        # wave 17 (R06 item 5): «Kaspersky Business Standard» = «… для бизнеса Стандартный»: the client's English line
        # words are aliases of a line name of the same vendor; that line goes first and nothing is «absent»
        alias = cognate_line(lines, query or "", ea)
        if alias is not None:
            ea = None
            lines = [alias] + [ln for ln in lines if ln is not alias]
            data["lines"] = lines
    if ea:
        word, closest = str(ea["edition_absent"]), str(ea.get("closest") or ea.get("title") or "")
        base = next((ln for ln in lines if ln.get("title") == closest), ea)
        ctx.edition_absent = {"word": word, "closest": closest, "line_id": base["line_id"]}
        if f"edition={word}" not in ctx.absent:
            ctx.absent.append(f"edition={word}")
        ctx.seen.add_words(word)
    if qty:
        ctx.slot_updates["quantity"] = qty
        # the default pick of a covering line is priced by code now: the model can show it with no extra step
        priced = 0
        for h, ln in zip(hits, lines):
            oid = g(as_dict(h), "offer_for_quantity")
            if not oid or priced >= 3:
                continue
            known = str(oid) in ctx.picks
            exact_before, ask_before = list(ctx.turn_exact), ctx.unit_ask
            view = _priced_view(price_offer(ctx.catalog, str(oid), qty, quantity_unit(ctx, qty)), ctx)
            ctx.turn_exact[:] = exact_before  # a hint, not a pick of this turn
            ctx.unit_ask = ask_before
            if ctx.statuses:
                ctx.statuses.pop()  # a hint, not a pick result of this turn
            if not known and str(oid) in ctx.picks:
                ctx.picks[str(oid)]["candidate"] = True
            if view.get("status") == "exact" and view.get("offer"):
                ln["default_pick"] = {"offer_id": view["offer"]["offer_id"], "name": view["offer"].get("name"),
                                      "quantity": view.get("quantity"), "covers": view.get("covers"),
                                      "explain": "новая, 12 мес., коммерческая (по умолчанию)"}
                priced += 1
    if query:
        needs = [as_dict(n) for n in ctx.catalog.need_categories(query) or []]
        if needs:
            data["need_hits"] = [{"need": g(n, "need", "title"), "category_ids": g(n, "category_ids", default=[]),
                                  "questions": (g(n, "questions", default=[]) or [])[:3]} for n in needs[:3]]
            ctx.slot_updates.setdefault("need", data["need_hits"][0]["need"])
            if g(needs[0], "need_id"):
                ctx.slot_updates.setdefault("need_id", needs[0]["need_id"])
            ctx.slot_updates.setdefault("need_categories", data["need_hits"][0]["category_ids"])
    matched = [x for ln in lines for x in ln.get("matched_offer_ids", [])]
    if matched:
        data["hint"] = (f"Слова запроса совпали с названиями предложений {', '.join(matched[:4])}: проверь их первыми "
                        f"(price_offer с количеством клиента).")
    newer_fn = getattr(ctx.catalog, "newer_priced", None)
    if query and callable(newer_fn) and not wants_renewal(ctx) and not any(
            ln.get("priced") and ln.get("new_buyer", True) and _covers_query(ln.get("title", ""), query) for ln in lines[:2]):
        try:  # «Windows 10 Pro»: no priced new licence of the named version; the newer version of the same product
            newer = [_line(h, ctx) for h in (newer_fn(query, limit=2) or [])]
        except Exception:  # optional method
            newer = []
        if newer:
            ctx.newer_found = True  # «новой лицензии названной версии с ценой нет» is a tool fact now
            data["newer"] = [{"line_id": x["line_id"], "title": x.get("title"), "price_from": x.get("price_from"),
                              "why": "новая версия того же продукта"} for x in newer]
            data["hint"] = (f"Новой лицензии названной версии с ценой в каталоге нет. Новая версия того же продукта: "
                            f"«{newer[0].get('title')}» — предложи её в этом ответе (pick_offer по line_id "
                            f"{newer[0]['line_id']}) с причиной «новая версия того же продукта». Позиции продления, "
                            f"легализации и техподдержки новому покупателю не предлагай.")
    if not lines and query:
        sim = similar_lines(ctx, query)
        if sim:
            data["similar"] = sim
    if not lines:
        ctx.search_empty += 1
        data["hint"] = "Ничего не найдено. Расширь запрос (категория, вендор) или задай клиенту уточняющий вопрос."
    if ctx.edition_absent and lines:
        e = ctx.edition_absent
        data["hint"] = (f"Редакции «{e['word']}» в каталоге нет. ПЕРВОЙ фразой скажи это и назови ближайшее: "
                        f"«{e['closest']}» (line_id {e['line_id']}). Если количество не названо — спроси число "
                        f"пользователей. Дополнения (ActiveSync, Connector, AntiVirus и т. п.) не предлагай, если клиент "
                        f"их не назвал.")
    return data, f"{len(lines)} линеек" + (f", потребность: {data['need_hits'][0]['need']}" if data.get("need_hits") else "")


# ---------------------------------------------------------------- pricing

def _q(x: Any) -> Decimal | None:
    if x is None or x == "":
        return None
    try:
        return Decimal(str(x))
    except InvalidOperation:
        return None


def _price_local(catalog: Any, offer_id: str, quantity: int | None) -> dict:
    """Fallback of Catalog.price_offer when the catalog has no such method."""
    off = catalog.get_offer(str(offer_id))
    if off is None:
        return {"status": "no_match", "explain": "нет такого предложения"}
    d = as_dict(off)
    price = _q(g(d, "price"))
    if not price:
        return {"status": "no_price", "offer": d, "quantity": quantity, "explain": "цена по запросу"}
    unit = g(d, "price_unit")
    if unit == "per_unit":
        lo = g(d, "qty_min", "band_from")
        hi = g(d, "qty_max", "band_to")
        q = quantity or int(lo or 1)
        if (lo is not None and q < int(lo)) or (hi is not None and q > int(hi)):
            return {"status": "quantity_out_of_band", "offer": d, "quantity": quantity,
                    "nearest": {"band": [_range(lo, hi)]}, "explain": f"позиция продаётся от {lo} до {hi} шт."}
        return {"status": "exact", "offer": d, "quantity": q, "unit_price": price, "total": price * q,
                "covers": q, "explain": "цена за 1 шт."}
    pack = g(d, "band_to")
    if pack and quantity and int(quantity) > int(pack):
        return {"status": "quantity_out_of_band", "offer": d, "quantity": quantity,
                "nearest": {"band": [f"до {pack}"]}, "explain": f"пакет рассчитан до {pack}"}
    if pack:
        return {"status": "exact", "offer": d, "quantity": 1, "unit_price": price, "total": price,
                "covers": int(pack), "explain": f"цена за пакет до {pack}"}
    q = quantity or 1
    return {"status": "exact", "offer": d, "quantity": q, "unit_price": price, "total": price * q,
            "covers": None, "explain": "цена за 1 шт."}


def price_offer(catalog: Any, offer_id: str, quantity: int | None, quantity_unit: str | None = None) -> dict:
    fn = getattr(catalog, "price_offer", None)
    if callable(fn):
        try:
            if quantity_unit and _kw_ok(fn, "quantity_unit"):
                return as_dict(fn(str(offer_id), quantity=quantity, quantity_unit=quantity_unit))
            return as_dict(fn(str(offer_id), quantity=quantity))
        except TypeError:
            return as_dict(fn(str(offer_id), quantity))
    return _price_local(catalog, offer_id, quantity)


def _store_pick(ctx: ToolContext, pr: dict, offer: dict | None, candidate: bool = False) -> None:
    if not offer or g(pr, "status") != "exact" or g(pr, "total") is None:
        return
    oid = offer["offer_id"]
    if candidate and oid in ctx.picks:
        return
    ctx.picks[oid] = {"candidate": True} if candidate else {}
    ctx.picks[oid] |= {"quantity": g(pr, "quantity"), "unit_price": _dec_str(g(pr, "unit_price")),
                      "total": _dec_str(g(pr, "total")), "covers": g(pr, "covers"),
                      "unit": offer.get("price_unit"), "explain": g(pr, "explain"),
                      "name": offer.get("name"), "coverage": g(pr, "coverage"),
                      "unit_kind": offer.get("unit_kind"), "unit_label": offer.get("unit_label")}
    if not candidate and oid not in ctx.turn_exact:
        ctx.turn_exact.append(oid)
    ctx.seen.add_number(g(pr, "quantity"))
    ctx.seen.add_number(g(pr, "covers"))


def _split(pr: dict) -> dict | None:
    slot = g(pr, "split_slot")
    vals = g(pr, "split_values")
    if not slot:
        opens = g(pr, "open_slots", default=[]) or []
        if not opens:
            return None
        slot = opens[0]
        vals = (g(pr, "nearest", default={}) or {}).get(slot)
    return {"slot": slot, "values": [v for v in (vals or []) if v is not None][:6]}


def _drop_addon_split(pr: dict, ctx: ToolContext) -> dict:
    """An ambiguous pick whose other options are add-ons the client did not name («Additional Managed Devices»):
    the one base option is the pick, priced in the client's unit (AnyDesk Solo for «1 администратор»)."""
    if g(pr, "status") != "ambiguous" or g(pr, "needs_unit_count"):
        return pr
    cands = [as_dict(c) for c in (g(pr, "candidates", default=[]) or [])]
    if len(cands) < 2 or ADDON_NAME_RE.search(" ".join(client_answers(ctx))):
        return pr
    base = [c for c in cands if not ADDON_NAME_RE.search(str(g(as_dict(g(c, "offer")) or {}, "display_name", "name",
                                                                default="")))]
    if len(base) != 1 or g(base[0], "status") != "exact":
        return pr
    one = base[0]
    off = as_dict(g(one, "offer")) or {}
    uq, _ = unit_quantity(ctx, off, g(one, "covers") or g(one, "quantity"))
    if uq is not None and str(uq) != str(g(one, "quantity")) and g(off, "price_unit") != "per_pack":
        again = price_offer(ctx.catalog, str(g(off, "id", "offer_id")), uq)
        if g(again, "status") == "exact":
            one = as_dict(again)
    return {**one, "line_id": g(pr, "line_id") or g(one, "line_id"),
            "explain": (str(g(one, "explain", default="") or "") + " Другие позиции линейки — дополнения, не сам "
                        "продукт.").strip()}


def _priced_view(pr: dict, ctx: ToolContext, slots: dict | None = None) -> dict:
    pr = _drop_addon_split(as_dict(pr) or {}, ctx)
    status = g(pr, "status", default="no_match")
    offer = _offer(g(pr, "offer"), ctx)
    data = {"status": status, "offer": offer, "quantity": g(pr, "quantity"), "covers": g(pr, "covers"),
            "unit_price": _num(g(pr, "unit_price")), "total": _num(g(pr, "total")),
            "explain": g(pr, "explain"), "open_slots": g(pr, "open_slots", default=[]),
            "nearest": g(pr, "nearest", default={})}
    _register_nearest(data["nearest"], ctx)
    ctx.seen.add_number(data["quantity"])
    if g(pr, "defaults_applied"):
        data["defaults_applied"] = pr["defaults_applied"]
    cands = [as_dict(c) for c in (g(pr, "candidates", default=[]) or [])][:4]
    # add-on offers («Additional Managed Devices») are not the product the client asked for, unless he named them
    said_addon = bool(ADDON_NAME_RE.search(" ".join(client_answers(ctx))))
    base = [c for c in cands if said_addon or not ADDON_NAME_RE.search(str(g(as_dict(g(c, "offer")) or c, "display_name",
                                                                             "name", default="")))]
    cands = base or cands
    # a priced option whose licence counts another unit than the client's number is priced again by code (item 1)
    if not g(pr, "needs_unit_count"):
        for i, c in enumerate(cands):
            off = as_dict(g(c, "offer")) or {}
            if not off or g(c, "status") != "exact" or g(c, "quantity") in (None, ""):
                continue
            uq, ask = unit_quantity(ctx, off, g(c, "quantity"))
            if g(off, "price_unit") == "per_pack" and not ask:
                continue
            if uq is not None and str(uq) != str(g(c, "covers") or g(c, "quantity")):
                again = price_offer(ctx.catalog, str(g(off, "id", "offer_id")), uq)
                if g(again, "status") == "exact":
                    cands[i] = as_dict(again)
    if g(pr, "needs_unit_count"):
        one = cands[0] if cands else {}
        off = _offer(g(one, "offer"), ctx) if g(one, "offer") is not None else offer
        if off:
            if g(one, "status") == "exact":
                _store_pick(ctx, one, off, candidate=True)
            ctx.unit_ask = {"offer_id": off["offer_id"], "question": g(pr, "unit_question"),
                            "label": g(pr, "unit_label")}
            data.update({"status": "ambiguous", "offer": off, "quantity": 1, "total": _num(g(one, "total")),
                         "needs_unit_count": True, "unit_question": g(pr, "unit_question"),
                         "unit_label": g(pr, "unit_label"), "split_slot": "unit_count"})
            data.pop("candidates", None)
            ctx.statuses.append("ambiguous")
            data["hint"] = (f"Лицензия считается на: {g(pr, 'unit_label')}. Число клиента — другая единица, умножать на "
                            f"него нельзя. Покажи карточку {off['offer_id']} с ценой за 1 шт. (без суммы на число "
                            f"клиента) и задай вопрос: {g(pr, 'unit_question')}")
            return {k: v for k, v in data.items() if v not in (None, [], {})}
    if cands:
        views = []
        for c in cands:
            if "offer" in c or "status" in c:  # a priced PickResult of one option
                v = {"status": g(c, "status"), "offer": _offer(g(c, "offer"), ctx), "quantity": g(c, "quantity"),
                     "covers": g(c, "covers"), "total": _num(g(c, "total")), "explain": g(c, "explain")}
                if v["offer"] and g(c, "status") == "exact":
                    _store_pick(ctx, c, v["offer"], candidate=True)
                views.append({k: x for k, x in v.items() if x is not None})
            else:
                views.append(_offer(c, ctx))
        data["candidates"] = views
        cand_ids = [v["offer"]["offer_id"] for v in views if isinstance(v, dict) and v.get("offer")]
    else:
        cand_ids = []
    if g(pr, "line_id"):
        data["line_id"] = g(pr, "line_id")
    ctx.statuses.append(status)
    if status == "exact":
        _store_pick(ctx, pr, offer)
        if data.get("defaults_applied"):
            data["hint"] = ("Код применил значения по умолчанию (defaults_applied): назови их клиенту одной короткой "
                            "фразой, например «новая лицензия на 12 месяцев для коммерческой организации».")
    elif status == "no_price":
        data["hint"] = ("Цены нет в каталоге (цена по запросу): цену даст менеджер. Покажи карточку и поставь handoff=true, "
                        "handoff_code=no_price в ответе.")
    elif status in ("no_match", "quantity_out_of_band"):
        data["hint"] = ("Такого значения нет. В ЭТОМ ответе прямо скажи клиенту, чего нет (слово «нет»), и назови "
                        "реальные варианты из nearest. Ничего не придумывай.")
        for k, v in (slots or {}).items():
            if k in (data["nearest"] or {}) and not (k == "org_type" and not ORG_SPECIAL_RE.search(ctx.client_text or "")):
                ctx.absent.append(f"{k}={v}")
        if status == "quantity_out_of_band":
            ctx.absent.append(f"quantity={data['quantity']}")
            mq = (data["nearest"] or {}).get("min_quantity")
            if mq:
                data["hint"] = (f"У этой линейки минимум {mq if not isinstance(mq, list) else mq[0]}: для количества "
                                f"клиента она не подходит. Скажи это словом «нет» и предложи линейки из nearest.lines "
                                f"(pick_offer по nearest.line_ids с количеством клиента).")
        elif not slots:
            ctx.absent.append("value")
        top = over_band_top(pr, data.get("nearest") or {}) if status == "quantity_out_of_band" else \
            _above_bands((data["nearest"] or {}).get("band"), g(pr, "quantity"))
        if top:
            ctx.over_band = {"quantity": int(g(pr, "quantity")), "max": top}
            data.pop("candidates", None)  # other products at this quantity are not an answer
            data["hint"] = (f"Количество {ctx.over_band['quantity']} больше самого большого диапазона каталога "
                            f"(до {top}): цену на такой объём даёт менеджер. Поставь handoff=true в ответе, не "
                            f"предлагай меньший диапазон или другой продукт.")
    elif status == "ambiguous":
        sp = _split(pr)
        if sp:
            sp["candidates"] = cand_ids
            data["split_slot"], data["split_values"] = sp["slot"], sp["values"]
            ctx.split = sp
            for v in sp["values"]:
                ctx.seen.add_edition(str(v)) if sp.get("slot") == "edition" else ctx.seen.add_words(str(v))
        data["hint"] = ("Несколько вариантов: задай клиенту ОДИН вопрос по split_slot, кнопки = split_values. "
                        "Не повторяй этот вызов.")
    return {k: v for k, v in data.items() if v not in (None, [], {})}


# ---------------------------------------------------------------- handlers

LIST_EXACT_KINDS = {"article", "offer_id", "url", "slug"}


def _holds_qty(o: dict, q: int) -> bool:
    if o.get("price_unit") == "per_unit":
        lo, hi = g(o, "qty_min", "band_from"), g(o, "qty_max", "band_to")
        return (lo is None or q >= int(lo)) and (hi is None or q <= int(hi))
    hi = g(o, "band_to")
    return hi is None or q <= int(hi)


_ART_TERM_RE = re.compile(r"(?<=-)(\d{1,2})M(?=-)", re.I)
_CLIENT_TERM_RE = re.compile(r"на\s+(\d+|два|три|пять)\s+(год\w*|лет)\b|на\s+(\d+)\s+мес", re.I)
_WORD_N = {"два": 2, "три": 3, "пять": 5}


def _term_article(code: str, ctx: ToolContext, slot_term: Any = None) -> str:
    """The article of the client's term when the client names another term than the article's («LBS-AC-12M-25-A3 …
    на 2 года» → LBS-AC-24M-25-A3, wave 9 r-101456), when such an article exists; else the code as given."""
    m = _ART_TERM_RE.search(code or "")
    terms = []
    for t in _CLIENT_TERM_RE.finditer(ctx.client_text or ""):
        n = (t.group(3) or t.group(1)).lower()
        v = int(n) if n.isdigit() else _WORD_N[n]
        terms.append(v if t.group(3) else 12 * v)
    if not m:
        try:
            if slot_term not in (None, "") and int(slot_term) > 0:
                terms.append(int(slot_term))  # the term the model read from the client's words («1 год в составе»)
        except (TypeError, ValueError):
            pass
        # wave 16 (R06 R1): an article with no term («PPT-86-LIC», a perpetual licence) and a client term in whole
        # years: the feed's term article of the same code («PPT-86-LIC-1Y», 66759) when it exists
        for months in reversed([x for x in terms if x and x % 12 == 0 and x <= 60]):
            alt = f"{code}-{months // 12}Y"
            try:
                hit = as_dict((ctx.catalog.lookup([alt]) or [None])[0])
            except Exception:  # noqa: BLE001  optional catalog method
                return code
            if g(hit, "status") == "found" and g(hit, "method") in (None, "exact", "article"):
                ctx.seen.add_words(alt)
                return alt
        return code
    # the client quotes the article's own term («… на 1 год») and asks another one («на 2 года»): the other one
    other = [x for x in terms if x != int(m.group(1)) and 0 < x <= 60]
    if not other:
        return code
    months = other[-1]
    alt = code[:m.start(1)] + str(months) + code[m.end(1):]
    try:
        hit = as_dict((ctx.catalog.lookup([alt]) or [None])[0])
    except Exception:  # noqa: BLE001  optional catalog method
        return code
    if g(hit, "status") == "found":
        ctx.seen.add_words(alt)
        return alt
    return code


def _lookup_list(a: dict, ctx: ToolContext) -> tuple[dict, str]:
    raw_items = [x for x in (a.get("items") or []) if x not in (None, "")][:20]
    items = []
    for x in raw_items:
        if isinstance(x, dict):
            code = str(x.get("code") or x.get("item") or "").strip()
            q = x.get("quantity")
            try:
                q = int(q) if q not in (None, "") else None
            except (TypeError, ValueError):
                q = None
            items.append((code, q, _clean_slots(x.get("slots"))))
        elif str(x).strip():
            items.append((str(x).strip(), None, {}))
    items = [i for i in items if i[0]]
    if not items:
        raise ToolArgError("items: нужен непустой список позиций")
    items = [(_term_article(code, ctx, (sl or {}).get("term_months")), q, sl) for code, q, sl in items]
    res = []
    hits = ctx.catalog.lookup([c for c, _, _ in items])
    for (code, qty, slots), raw in zip(items, hits):
        d = as_dict(raw)
        item: dict = {"code": code, "status": g(d, "status", default="not_found")}
        kind = g(d, "kind")
        offers = list(g(d, "offers", default=[]) or [])
        if not offers and g(d, "offer") is not None:
            offers = [g(d, "offer")]
        elif not offers and g(d, "offer_id"):
            off = ctx.catalog.get_offer(str(d["offer_id"]))
            if off is not None:
                offers = [off]
        offers = [as_dict(o) for o in offers]
        # catalog wave 4: LookupHit.method == "fuzzy" = a guess; confirm with the client before pricing
        fuzzy = bool(g(d, "fuzzy")) or g(d, "method") == "fuzzy" or any(o.get("fuzzy") for o in offers)
        if g(d, "method"):
            item["method"] = g(d, "method")
        if not fuzzy:
            ctx.list_lines.update(str(g(o, "line_id")) for o in offers if g(o, "line_id"))
        if offers:
            pool = offers
            if qty and len(pool) > 1:
                pool = [o for o in pool if _holds_qty(o, qty)] or pool
            exact = len(pool) == 1 and not fuzzy
            if exact or (kind in LIST_EXACT_KINDS and len(offers) == 1 and not fuzzy):
                o = pool[0]
                pr = price_offer(ctx.catalog, str(g(o, "offer_id", "id")), qty)
                view = _priced_view(pr, ctx)
                if view.get("offer") is None:
                    view["offer"] = _offer(o, ctx)
                item.update({"status": view["status"] if view["status"] != "exact" else "priced",
                             **{k: v for k, v in view.items() if k != "status"}})
                ctx.list_cards.append(view["offer"]["offer_id"])
            else:
                item["status"] = "candidates"
                item["fuzzy"] = fuzzy or None
                item["offers"] = [_offer(o, ctx) for o in pool[:4]]
                lids = list(dict.fromkeys(str(g(o, "line_id")) for o in offers if g(o, "line_id")))[:3]
                if len(lids) > 1 and (qty or slots) and not fuzzy:
                    # one article in several lines (a feed trap): pick in each line with the client's values
                    picks = []
                    for lid in lids:
                        pr, _, _ = pick_with_defaults(ctx, lid, qty, dict(slots))
                        if g(pr, "status") == "exact":
                            view = _priced_view(pr, ctx, slots)
                            picks.append({"line_id": lid, **view})
                            ctx.list_cards.append(view["offer"]["offer_id"])
                    if picks:
                        item["line_picks"] = picks
                        item["hint"] = "Артикул есть в нескольких линейках: line_picks = точные позиции с нужными значениями."
                item["n_matched"] = g(d, "n_matched") or len(offers)
                item["hint"] = "Несколько позиций: покажи их карточками и задай ОДИН вопрос."
                ctx.list_cards.extend(o["offer_id"] for o in item["offers"])
        else:
            lines = [as_dict(x) for x in (g(d, "lines", default=[]) or [])]
            if not lines and g(d, "line") is not None:
                lines = [as_dict(d["line"])]
            elif not lines and g(d, "line_id"):
                lines = [{"line_id": d["line_id"], "title": g(d, "display_name", "title")}]
            if lines:
                item["lines"] = [_line(x, ctx) for x in lines[:3]]
                if qty or slots:
                    lid = item["lines"][0]["line_id"]
                    pr, slots, note = pick_with_defaults(ctx, lid, qty, slots)
                    if note:
                        item["note"] = note
                    if g(pr, "status") == "ambiguous" and g(pr, "split_slot") == "org_type":
                        # a position list for a company: take the commercial option of the split
                        com = [c for c in g(pr, "candidates", default=[]) or []
                               if g(as_dict(g(c, "offer")) or {}, "org_type") == "commercial"]
                        if len(com) == 1:
                            pr = as_dict(com[0])
                    view = _priced_view(pr, ctx, slots)
                    item.update({"status": "priced" if view["status"] == "exact" else view["status"],
                                 "pick": view, "line_id": lid})
                    if view.get("offer") and view["status"] in ("exact", "no_price"):
                        ctx.list_cards.append(view["offer"]["offer_id"])
        if fuzzy:
            item["fuzzy"] = True
        if item["status"] == "not_found" and g(d, "suggestions"):
            sug = [str(x) for x in d["suggestions"]][:3]
            item["suggestions"] = sug
            ctx.suggestions[code] = sug
            for x in sug:
                ctx.seen.add_words(x)
            item["hint"] = (f"Такого артикула нет. Скажи это и спроси, не имел ли клиент в виду: {', '.join(sug)}. "
                            f"Это не повод передавать менеджеру.")
        ctx.list_items.append({"code": code, "status": item["status"],
                               "offer_id": (item.get("offer") or {}).get("offer_id")})
        res.append({k: v for k, v in item.items() if v is not None})
    found = sum(1 for r in res if r["status"] != "not_found")
    priced = sum(1 for r in res if r["status"] == "priced")
    data = {"items": res[:MAX_OFFERS]}
    if len(res) > 1:
        data["hint"] = ("Ответь одним сообщением: карточка на каждую найденную позицию (cards) и короткая строка "
                        "статуса для каждой ненайденной или без цены.")
    return data, f"найдено {found} из {len(res)}, с ценой {priced}"


def over_band_top(pr: dict, nearest: dict) -> int | None:
    """The largest quantity the catalog sells when the client's quantity is above it, from the catalog's own numbers
    (wave 7): the line's largest band `max_quantity` wins; a pack that covers the quantity is never «over»; the nearest
    band list (it may hold only the bands next to the failure, «до 10») counts only when nothing else is known."""
    try:
        q = int(g(pr, "quantity"))
    except (TypeError, ValueError):
        return None
    off = as_dict(g(pr, "offer")) or {}
    pack = g(off, "pack_size") or (g(off, "band_to") if g(off, "price_unit") == "per_pack" else None)
    try:
        if pack and q <= int(pack):
            return None
    except (TypeError, ValueError):
        pass
    mx = nearest.get("max_quantity")
    if isinstance(mx, (list, tuple)):
        mx = mx[0] if mx else None
    if mx not in (None, ""):
        try:
            return int(mx) if q > int(mx) else None
        except (TypeError, ValueError):
            pass
    tops = [int(x) for x in (pack, g(off, "band_to")) if x not in (None, "") and str(x).isdigit()]
    above = _above_bands(nearest.get("band"), q)
    if above is None:
        return None
    top = max([above] + tops)
    return top if q > top else None


def _above_bands(bands: Any, quantity: Any) -> int | None:
    """The upper end of the largest band when the quantity is above ALL bands (no open «от N» band), else None."""
    try:
        q = int(quantity)
    except (TypeError, ValueError):
        return None
    tops = []
    for b in bands or []:
        nums = [int(x) for x in re.findall(r"\d+", str(b))]
        if not nums or re.match(r"\s*от\s", str(b)):
            return None
        tops.append(nums[-1])
    return max(tops) if tops and q > max(tops) else None


def page_context(ctx: ToolContext, url: str | None) -> str:
    """What the client's page shows, resolved once by code (no model step): «offer_id=…: name» or «line_id=…: title».
    The ids go into Seen, so the model may use them; the page is a hint, never a card by itself."""
    if not url or len([p for p in re.sub(r"https?://[^/]+", "", url).split("/") if p]) < 2:
        return ""
    try:
        hit = as_dict((ctx.catalog.lookup([url]) or [None])[0]) or {}
    except Exception:  # a page the catalog cannot parse: the model may still call lookup_list
        return ""
    if g(hit, "status") != "found":
        return "в каталоге не найдена"
    offers = [as_dict(o) for o in (g(hit, "offers", default=[]) or [])][:2]
    if not offers and g(hit, "offer_id"):
        off = ctx.catalog.get_offer(str(hit["offer_id"]))
        offers = [as_dict(off)] if off is not None else []
    parts = []
    for o in offers:
        v = _offer(o, ctx)
        if v:
            parts.append(f"offer_id={v['offer_id']}: {v.get('name')}")
    if not parts:
        lines = [as_dict(x) for x in (g(hit, "lines", default=[]) or [])][:2]
        if not lines and g(hit, "line_id"):
            lines = [{"line_id": hit["line_id"], "title": g(hit, "display_name", "title")}]
        for ln in lines:
            v = _line(ln, ctx)
            parts.append(f"line_id={v['line_id']}: {v.get('title')}")
    return "; ".join(parts)[:400]


def _register_nearest(nearest: dict | None, ctx: ToolContext) -> None:
    """Record the real values that a no_match result offers (editions, sibling lines)."""
    nearest = nearest or {}
    for key, vals in nearest.items():
        vals = [v for v in vals or [] if v is not None]
        if key == "line_ids":
            titles = nearest.get("lines") or []
            for i, lid in enumerate(vals):
                ctx.seen.add_line(str(lid), titles[i] if i < len(titles) else None)
        else:
            for v in vals:
                ctx.seen.add_edition(str(v)) if key in ("edition", "editions") else ctx.seen.add_words(str(v))


def _range(lo: Any, hi: Any) -> str | None:
    if lo is None and hi is None:
        return None
    if hi is None:
        return f"от {lo}"
    return f"{lo}-{hi}" if lo is not None else f"до {hi}"


def _resolve_line(lid: Any, ctx: ToolContext) -> str:
    """Accept an offer id where a line id is expected: models mix them up."""
    if not lid:
        raise ToolArgError("line_id обязателен")
    lid = str(lid)
    if lid not in ctx.seen.line_ids and lid in ctx.seen.offer_ids:
        off = ctx.catalog.get_offer(lid)
        if off is not None and g(as_dict(off), "line_id"):
            return str(as_dict(off)["line_id"])
    return lid


def _line_variants(a: dict, ctx: ToolContext) -> tuple[dict, str]:
    lid = _resolve_line(a.get("line_id"), ctx)
    if lid in ctx.exact_lines:
        return {"note": "Позиция этой линейки уже подобрана (pick_offer exact). line_variants не нужен: отвечай."}, \
            "пропуск: уже exact"
    slots = _clean_slots(a.get("slots"))
    fam = getattr(ctx.catalog, "family_variants", None)
    # family-wide: sibling lines («MDaemon» + «MDaemon Messaging Server») hold terms and editions too
    vm = as_dict(fam(str(lid), **slots) if callable(fam) else ctx.catalog.line_variants(str(lid), **slots))
    offers = [_offer(o, ctx) for o in (g(vm, "offers", default=[]) or [])][:MAX_OFFERS]
    dims = g(vm, "dimensions", default={}) or {}
    for dim, vals in dims.items():
        for v in vals or []:
            ctx.seen.add_edition(str(v)) if dim == "edition" else ctx.seen.add_words(str(v))
            ctx.seen.add_number(v) if isinstance(v, int) else None
    data = {"line": _line(g(vm, "line"), ctx) if g(vm, "line") else {"line_id": lid},
            "dimensions": dims, "open_slots": g(vm, "open_slots", default=[]), "offers": offers,
            "n_offers": g(vm, "n_offers"), "n_priced": g(vm, "n_priced")}
    if g(vm, "family_id"):
        data["family_id"] = vm["family_id"]
    if len(g(vm, "lines_used", default=[]) or []) > 1:
        data["lines_used"] = vm["lines_used"]
        for x in vm["lines_used"]:
            ctx.seen.line_ids.add(str(x))
    if g(vm, "nearest"):
        data["nearest"] = vm["nearest"]
        _register_nearest(vm["nearest"], ctx)
        for k, v in slots.items():
            if k in vm["nearest"] and k != "org_type":  # an organisation type the model guessed is not the client's ask
                ctx.absent.append(f"{k}={v}")
                _mark_absent(ctx, str(lid))
        data["hint"] = "Значения из nearest в каталоге нет: скажи это клиенту прямо в этом ответе."
    # a word the client typed for this product (an edition such as «Standard») that no value of the family holds
    fam_titles = []
    fl = getattr(ctx.catalog, "family_lines", None)
    if callable(fl):
        try:
            fam_titles = [f"{g(as_dict(x), 'title', default='')} {g(as_dict(x), 'line_id', default='')}"
                          for x in fl(str(lid)) or []]
        except Exception:  # optional method
            fam_titles = []
    family_text = " ".join([json.dumps(dims, ensure_ascii=False), json.dumps(data["line"], ensure_ascii=False)]
                           + [o.get("name") or "" for o in offers] + [str(x) for x in g(vm, "lines_used", default=[]) or []]
                           + fam_titles).lower()
    from app.agent.checker import COMMON_LATIN, EN_COMMON  # noqa: PLC0415
    title_words = set(re.findall(r"[a-z][a-z0-9+]{3,}", family_text))
    client_words = [w for w in re.findall(r"[A-Za-z][A-Za-z0-9+]{3,}", ctx.client_text)
                    if w.lower() not in COMMON_LATIN and w.lower() not in EN_COMMON]
    if any(w.lower() in title_words for w in client_words):  # the client is talking about this product
        for w in client_words:
            if w.lower() not in title_words and f"edition={w}" not in ctx.absent:
                ctx.absent.append(f"edition={w}")
                data["absent"] = data.get("absent", []) + [w]
        if data.get("absent"):
            data["hint"] = (f"Значений {', '.join(data['absent'])} у этого продукта в каталоге нет: скажи прямо "
                            f"«… в каталоге нет», назови реальные редакции и спроси пользователей и срок.")
    if g(vm, "n_offers") and not g(vm, "n_priced"):
        ctx.statuses.append("no_price_line")
        data["hint"] = ("У этой линейки в каталоге нет ни одной цены (цена по запросу): не уточняй редакцию, "
                        "поставь handoff=true, handoff_code=no_price в ответе.")
    ctx.slot_updates.update({"line_id": str(lid), **slots})
    return data, f"{data['n_offers']} предложений, открыто: {', '.join(map(str, data['open_slots'])) or 'нет'}"


def _mark_absent(ctx: ToolContext, line_id: str) -> None:
    ctx.absent_families.add(_family_of(ctx, line_id))
    get_line = getattr(ctx.catalog, "get_line", None)
    vendor = None
    if callable(get_line):
        try:
            vendor = g(as_dict(get_line(line_id)) or {}, "vendor")
        except Exception:  # optional method
            vendor = None
    if vendor is None and line_id in ctx.seen.line_ids:
        vendor = next((g(as_dict(o), "vendor") for o in [ctx.catalog.get_offer(x) for x in ctx.seen.offer_ids]
                       if o is not None and g(as_dict(o), "line_id") == line_id), None)
    if vendor:
        ctx.absent_vendors.add(str(vendor))


def _family_of(ctx: ToolContext, line_id: str) -> str:
    get_line = getattr(ctx.catalog, "get_line", None)
    if callable(get_line):
        try:
            ln = as_dict(get_line(line_id))
        except Exception:  # optional method
            ln = None
        if ln and ln.get("family_id"):
            return str(ln["family_id"])
    return line_id


def _qty_arg(a: dict) -> int | None:
    qty = a.get("quantity")
    try:
        return int(qty) if qty not in (None, "") else None
    except (TypeError, ValueError):
        raise ToolArgError("quantity: целое число")


def pick_with_defaults(ctx: ToolContext, lid: str, qty: int | None, slots: dict) -> tuple[dict, dict, str | None]:
    """pick_offer plus two code rules. Returns (pick result, slots used, note for the model).

    1. org_type=home that the line does not have: the client is a private person, not an edition; pick again
       without org_type (the legal-only rule of the loop still applies to the result).
    2. an org_type split that the client did not ask about: a commercial organisation is the default."""
    plats = dialog_platforms(ctx)
    pkw = {"platform": plats} if plats and _kw_ok(ctx.catalog.pick_offer, "platform") else {}
    qu = quantity_unit(ctx, qty)
    if qu and _kw_ok(ctx.catalog.pick_offer, "quantity_unit"):
        pkw["quantity_unit"] = qu
    ct = client_type(ctx)
    if ct and "client_type" not in slots and _kw_ok(ctx.catalog.pick_offer, "client_type"):
        pkw["client_type"] = ct
    pr = as_dict(ctx.catalog.pick_offer(str(lid), quantity=qty, **pkw, **slots))
    note = None
    if (g(pr, "status") == "no_match" and slots.get("org_type") == "home"
            and "org_type" in (g(pr, "nearest", default={}) or {})):
        slots = {k: v for k, v in slots.items() if k != "org_type"}
        pr = as_dict(ctx.catalog.pick_offer(str(lid), quantity=qty, **pkw, **slots))
        note = ("Отдельной версии для дома у линейки нет: показаны обычные позиции. Если позиция только для юрлиц "
                "(buyer=legal), скажи это.")
    if g(pr, "status") == "no_match" and slots.get("org_type") == "commercial":
        # wave 11 (r-102883): «Office для дома и бизнеса 2024» is typed «для дома» in the feed but sold to companies;
        # a commercial client never gets «нет цены» for it: pick again without org_type (home-only names stay out by
        # the organisation rule of the loop)
        pr2 = as_dict(ctx.catalog.pick_offer(str(lid), quantity=qty, **pkw,
                                             **{k: v for k, v in slots.items() if k != "org_type"}))
        off = as_dict(g(pr2, "offer")) or {}
        if g(pr2, "status") in ("exact", "no_price") and re.search(r"дома\s+и\s+бизнес|home\s*(?:&|and)\s*business",
                                                                   str(g(off, "display_name", "name", default="")), re.I):
            pr, slots = pr2, {k: v for k, v in slots.items() if k != "org_type"}
    if (g(pr, "status") == "ambiguous" and g(pr, "split_slot") == "org_type" and not slots.get("org_type")
            and not ORG_SPECIAL_RE.search(ctx.client_text or "") and not ctx.dialog_slots.get("org_type")):
        pr2 = as_dict(ctx.catalog.pick_offer(str(lid), quantity=qty, **pkw, **{**slots, "org_type": "commercial"}))
        if g(pr2, "status") in ("exact", "ambiguous", "no_price"):
            pr, slots = pr2, {**slots, "org_type": "commercial"}
            note = "Тип организации не назван: взята коммерческая организация (по умолчанию), скажи это одной фразой."
    return pr, slots, note


def similar_lines(ctx: ToolContext, line_or_text: str, limit: int = 3) -> list[dict]:
    """Catalog.similar (wave 4): close lines for a product that does not exist as named, each with why."""
    fn = getattr(ctx.catalog, "similar", None)
    if not callable(fn) or not line_or_text:
        return []
    plats = dialog_platforms(ctx)
    try:
        hits = fn(line_or_text, limit=limit, **({"platform": plats} if plats and _kw_ok(fn, "platform") else {})) or []
    except Exception:  # optional method
        return []
    out = []
    for h in hits[:limit]:
        v = _line(h, ctx)
        d = as_dict(h)
        out.append({"line_id": v["line_id"], "title": v.get("title"), "why": g(d, "why"),
                    "in_stock": g(d, "in_stock")})
    return out


def client_edition(ctx: ToolContext, line_id: str) -> str | None:
    """The edition word that the client wrote and that a PRICED offer of this line holds («Воронеж» for Astra 1.8),
    else None. Only an exact value of the line counts, so a word of another slot never filters."""
    from app.catalog.names import _EDITION_RX, edition_synonym  # noqa: PLC0415
    words = [m.group(0) for t in client_answers(ctx) for m in _EDITION_RX.finditer(t or "")]
    if not words:
        return None
    fn = getattr(ctx.catalog, "line_variants", None)
    if not callable(fn):
        return None
    try:
        dims = g(as_dict(fn(line_id)), "dimensions", default={}) or {}
    except Exception:  # noqa: BLE001
        return None
    have = [str(v) for v in (dims.get("edition") or []) if v]
    vendor = line_id.split("/", 1)[0]
    for w in reversed(words):
        c = edition_synonym(w, "астра" if "astra" in vendor else vendor).lower().replace("ё", "е")
        hit = [h for h in have if c in [p.strip().lower().replace("ё", "е") for p in h.split(",")]]
        exact = [h for h in hit if h.lower().replace("ё", "е") == c]
        if exact or hit:
            return (exact or hit)[0] if exact or len(hit) == 1 else c[:1].upper() + c[1:]
    return None


def _pick_offer(a: dict, ctx: ToolContext) -> tuple[dict, str]:
    lid = _resolve_line(a.get("line_id"), ctx)
    qty = _qty_arg(a)
    slots = _clean_slots(a.get("slots"))
    key = json.dumps([lid, qty, slots], sort_keys=True, ensure_ascii=False)
    if key in ctx.bad_calls:
        raise ToolArgError("этот вызов уже вернул ambiguous или no_match: не повторяй его, задай клиенту один "
                           "вопрос (split_slot) или передай менеджеру")
    if ctx.n_bad >= 2:
        raise ToolArgError("два неудачных подбора за ход: остановись, задай клиенту один вопрос или передай менеджеру")
    if not slots.get("edition"):
        named = client_edition(ctx, str(lid))
        if named:
            slots = {**slots, "edition": named}  # wave 12 (batch 3 item O): the edition the client named is a filter
    pr, slots, note = pick_with_defaults(ctx, str(lid), qty, slots)
    data = _priced_view(pr, ctx, slots)
    if note:
        data["note"] = note
    status = data["status"]
    if status in ("ambiguous", "no_match"):
        ctx.bad_calls.add(key)
        ctx.n_bad += 1
    if status == "no_match" and {k for k in slots if k != "org_type"} & set((data.get("nearest") or {}).keys() or slots):
        _mark_absent(ctx, str(lid))
    if status == "no_match":
        sim = similar_lines(ctx, str(lid))
        if sim:
            data["similar"] = sim
            data["hint"] = (data.get("hint", "") + " Близкие продукты из каталога — similar (с причиной why): "
                            "предложи первый как «близкий продукт из каталога» и назови причину.").strip()
    if status == "exact":
        ctx.exact_lines.add(str(lid))
        if data.get("line_id"):
            ctx.exact_lines.add(str(data["line_id"]))
    ctx.slot_updates.update({"line_id": str(lid), "quantity": qty, **slots})
    offer = data.get("offer")
    return data, f"{status}" + (f": {offer['name']}" if offer else "")


def _price_offer(a: dict, ctx: ToolContext) -> tuple[dict, str]:
    oid = str(a.get("offer_id") or "").strip()
    if not oid:
        raise ToolArgError("offer_id обязателен")
    qty = _qty_arg(a)
    off0 = as_dict(ctx.catalog.get_offer(oid)) if callable(getattr(ctx.catalog, "get_offer", None)) else None
    if off0 and addon_not_asked(str(g(off0, "display_name", "name", default="")), ctx):
        # wave 9 (AnyDesk «Additional Managed Devices (bundle of 100)» × 60 = 1.5 млн ₽): an add-on of the base licence
        # is never priced for a client who did not ask for more devices, connections or modules
        ctx.statuses.append("addon_not_asked")
        return {"status": "addon_not_asked", "offer_id": oid,
                "hint": ("Это дополнение к базовой лицензии (пакет устройств, подключений или модулей), не сам продукт. "
                         "Клиент дополнений не просил: не показывай эту позицию и не считай её. Предложи базовую "
                         "редакцию линейки × 1 (на число администраторов или пользователей). Если лимит управляемых "
                         "устройств в каталоге не указан, скажи: «лимит управляемых устройств уточнит менеджер».")}, \
            "addon_not_asked"
    pr = price_offer(ctx.catalog, oid, qty, quantity_unit(ctx, qty))
    data = _priced_view(pr, ctx)
    if qty:
        ctx.slot_updates["quantity"] = qty
    return data, data["status"] + (f": {data['offer']['name']}" if data.get("offer") else "")


def _need_variants_local(ctx: ToolContext, cats: list[int], qty: int | None, slots: dict) -> list[dict]:
    hits = ctx.catalog.search_lines(None, category_ids=cats, priced_only=True, limit=12)
    out, vendors = [], set()
    for h in hits:
        hd = as_dict(h)
        if hd.get("vendor") in vendors:
            continue
        pr = as_dict(ctx.catalog.pick_offer(str(hd["line_id"]), quantity=qty, **{"license_kind": "new", **slots}))
        if g(pr, "status") != "exact":
            pr = as_dict(ctx.catalog.pick_offer(str(hd["line_id"]), quantity=qty, **slots))
        if g(pr, "status") == "exact":
            out.append(pr)
            vendors.add(hd.get("vendor"))
        if len(out) == 2:
            break
    return out


def client_answers(ctx: ToolContext) -> list[str]:
    """The client's messages of this dialog (masked), oldest first; the current one included."""
    msgs = getattr(ctx.store, "messages", None)
    out = []
    if callable(msgs):
        try:
            out = [m.get("masked") or m.get("content") or "" for m in msgs(ctx.dialog_id) if m.get("role") == "user"]
        except Exception:  # a store without the method: the current text only
            out = []
    if ctx.client_text and (not out or out[-1] != ctx.client_text):
        out.append(ctx.client_text)
    return [t for t in out if t][-6:]


def _need_extra(fn: Any, a: dict, ctx: ToolContext) -> dict:
    """Optional arguments of Catalog.need_variants: text (the model's words about the environment) and hints
    (the client's own answers), passed only when the catalog accepts them."""
    import inspect  # noqa: PLC0415
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return {}
    extra: dict = {}
    if "text" in params:
        # the client's own words go with the model's: a seat range («130-150»), a school, a console are read there
        own = " ".join(client_answers(ctx))
        txt = " | ".join(x for x in ((a.get("query") or "").strip(), own.strip()) if x)
        if txt:
            extra["text"] = txt[:1500]
    if "hints" in params:
        extra["hints"] = client_answers(ctx)
    if "need_id" in params:
        nid = ctx.slot_updates.get("need_id") or ctx.dialog_slots.get("need_id")
        if not nid:  # the need map on the client's own words (the model may skip catalog_search for a need)
            try:
                hits = ctx.catalog.need_categories(" ".join(client_answers(ctx))) or []
                nid = g(as_dict(hits[0]), "need_id") if hits else None
            except Exception:  # optional method
                nid = None
        if nid:
            extra["need_id"] = nid
            ctx.slot_updates["need_id"] = nid
    plats = dialog_platforms(ctx)
    if plats and "platform" in params:
        extra["platform"] = plats
    if "must_cover" in params:
        try:
            from app.catalog.needs import text_cover  # noqa: PLC0415
            cover = text_cover(" ".join(client_answers(ctx)))
        except Exception:  # optional
            cover = []
        cats_now = {int(c) for c in (ctx.slot_updates.get("need_categories") or ctx.dialog_slots.get("need_categories")
                                     or []) if str(c).lstrip("-").isdigit()}
        if cats_now and not cats_now & GATE_CATEGORIES:
            cover = []  # wave 21: «почта, файлы, рабочие станции» are the protection needs' words only
        if cover:
            extra["must_cover"] = cover
    return extra


NEED_GATE_QUESTION = ("Чтобы подобрать точно: где работает почта и файлы (свой почтовый сервер, например Exchange, или "
                      "облако) и какая ОС на компьютерах?")
_INFRA_RE = re.compile(r"облак|cloud|яндекс\s*360|gmail|mail\.ru|сво\w+\s+сервер|локальн|on-?prem|exchange|"
                       r"файлов\w+\s+сервер|почтов\w+\s+сервер|windows|linux|astra|астр[аеы]|ред\s*ос|macos",
                       re.IGNORECASE)


# wave 21 (R07 D5): the mail and file server question belongs to the company protection needs only (mail security,
# business antivirus); a home user («домашний комп и телефон жены») never gets it
GATE_CATEGORIES = {650, 687, 3656}
GATE_WORDS_RE = re.compile(r"защит\w*|антивирус\w*|почт\w*", re.IGNORECASE)
HOME_CLIENT_RE = re.compile(r"домашн\w*|для\s+дома|\bдома\b|физлиц\w*|физическ\w+\s+лиц\w*|для\s+себя|жен[аеыу]\b|"
                            r"семь[яиюе]|ребен\w*|ребён\w*", re.IGNORECASE)


def infra_known(ctx: ToolContext) -> bool:
    """The client already named the infrastructure (a platform, a mail or file server, the cloud)."""
    return bool(dialog_platforms(ctx)) or bool(_INFRA_RE.search(" ".join(client_answers(ctx))))


def _need_variants(a: dict, ctx: ToolContext) -> tuple[dict, str]:
    cats = [int(c) for c in a.get("category_ids") or [] if str(c).lstrip("-").isdigit()]
    if not cats:
        raise ToolArgError("category_ids: нужен список id категорий из карты потребностей")
    qty = _qty_arg(a) or ctx.slot_updates.get("quantity") or ctx.dialog_slots.get("quantity")
    texts = client_answers(ctx)
    seats = seat_quantity(texts)
    raw_nums = {int(x) for t in texts for x in re.findall(r"\d+", t or "")}
    if seats and qty and int(qty) != seats and (int(qty) not in raw_nums or int(qty) < seats):
        # wave 17 (item 0): «50 сотрудников» + a mail server and a file server is 50, never the model's sum 51 / 52
        qty = seats
    slots = _clean_slots(a.get("slots"))
    if (not ctx.dialog_slots.get("proposed") and int(ctx.dialog_slots.get("questions_asked", 0)) == 0
            and (set(cats) & GATE_CATEGORIES or GATE_WORDS_RE.search(" ".join(texts)))
            and not HOME_CLIENT_RE.search(" ".join(texts))
            and not infra_known(ctx)):
        # wave 12 (R04b item 11): the refusal names the exact next step; a second call in the same turn is not
        # refused again (the loop asks the question by code, no second model round)
        ctx.need_gate_refusals = getattr(ctx, "need_gate_refusals", 0) + 1
        raise ToolArgError(f"не вызывай need_variants в этом ходе: задай клиенту вопрос: «{NEED_GATE_QUESTION}» "
                           f"и закончи ответ")
    fn = getattr(ctx.catalog, "need_variants", None)
    ct = client_type(ctx)
    if ct and callable(fn) and _kw_ok(fn, "client_type"):
        slots = {**slots, "client_type": ct}
    if callable(fn):
        prs: list = []
        extra = _need_extra(fn, a, ctx)
        # defaults for a first purchase: a new licence for 1 year; relaxed when the catalog has no 2 such variants
        for kw in ({"license_kind": "new", "term_months": 12, **slots}, {"license_kind": "new", **slots}, slots):
            prs = [as_dict(r) for r in fn(cats, qty, n=2, **extra, **kw) or []]
            if len(prs) >= 2:
                break
    else:
        prs = _need_variants_local(ctx, cats, qty, slots)
    views, ids = [], []
    for pr in prs:
        parts = [as_dict(b) for b in (g(pr, "bundle", default=[]) or [])]
        if parts:  # two lines that together cover the need: each priced, the total = the sum (catalog numbers)
            pv = [_priced_view(b, ctx) for b in parts]
            pv = [x for x in pv if x.get("offer") and x.get("status") == "exact"]
            if len(pv) == 2:
                cov = list(g(pr, "covers_needs", default=[]) or [])
                bids = [x["offer"]["offer_id"] for x in pv]
                total = _num(g(pr, "total"))
                ctx.bundles.append({"ids": bids, "total": _dec_str(g(pr, "total")), "covers": cov})
                ctx.seen.add_number(total)
                views.append({"bundle": pv, "total": total, "covers_needs": cov,
                              "reason": "вместе закрывают " + ", ".join(cov) if cov else "вместе закрывают задачу"})
                ids += bids
            continue
        v = _priced_view(pr, ctx)
        cov, miss = list(g(pr, "covers_needs", default=[]) or []), list(g(pr, "missing_needs", default=[]) or [])
        if cov or miss:
            v["covers_needs"], v["missing_needs"] = cov, miss
            v["reason"] = cover_reason(cov, miss)
            for w in cov + miss:
                ctx.seen.add_words(w)
            if v.get("offer") and cov:
                ctx.cover_needs[v["offer"]["offer_id"]] = cov
            if v.get("offer"):
                ctx.missing_needs[v["offer"]["offer_id"]] = miss
        if g(pr, "coverage"):
            v["coverage"] = g(pr, "coverage")
        mm = [str(x) for x in (g(pr, "mismatch", default=[]) or [])]
        if mm and v.get("offer"):
            v["mismatch"] = mm
            ctx.mismatch[v["offer"]["offer_id"]] = mm
            ctx.seen.add_words(" ".join(mm))
        if g(pr, "only_one_covers") and v.get("offer"):
            v["only_one_covers"] = True
            ctx.only_one = v["offer"]["offer_id"]
        m = re.search(r"назвал\s+диапазон\s+(\d+)\s*-\s*(\d+)", str(g(pr, "explain", default="") or ""))
        if m and not ctx.range_note:
            ctx.range_note = f"Диапазон {m.group(1)}-{m.group(2)} посчитал по верхней границе: {m.group(2)}."
        off = as_dict(g(pr, "offer")) or {}
        if plats_known(ctx) and v.get("offer") and not off.get("platforms"):
            v["platform_unknown"] = True
            ctx.platform_unknown.add(v["offer"]["offer_id"])
        views.append(v)
        if v.get("offer"):
            ids.append(v["offer"]["offer_id"])
    ctx.variant_ids = list(dict.fromkeys(ids))
    # wave 17 (item 0): the two top variants the code ranked (single priced offers, not bundles): the cards of the
    # first proposal are these two in this order (app/agent/loop.py _guards, rule 2)
    top = views[:2]
    if (len(top) == 2 and all(v.get("offer") and not v.get("bundle") and v.get("status") == "exact" for v in top)
            and top[0]["offer"]["offer_id"] != top[1]["offer"]["offer_id"]):
        ctx.variant_pair = [str(top[0]["offer"]["offer_id"]), str(top[1]["offer"]["offer_id"])]
    if qty:
        ctx.slot_updates["quantity"] = qty
    data: dict = {"variants": views}
    if len(views) < 2:
        data["hint"] = "Меньше двух вариантов с ценой: подбери второй через catalog_search + pick_offer."
    else:
        data["hint"] = ("Покажи ОБА варианта карточками в одном ответе, по строке причины на каждый, "
                        "со словами клиента. Если у варианта есть reason (что он закрывает из задач клиента), "
                        "скажи его как есть. Вариант bundle — это ОДИН вариант из двух карточек: «вместе закрывают …», "
                        "итог = сумма. У варианта с mismatch прямо скажи, что не совпадает с запросом.")
    return data, f"{len(views)} вариантов"


def plats_known(ctx: ToolContext) -> bool:
    return bool(dialog_platforms(ctx))


def cover_reason(cov: list[str], miss: list[str]) -> str:
    """One line on what a variant covers of the client's needs, in the client's words."""
    acc = [{"почта": "почту"}.get(w, w) for w in cov]
    if cov and not miss:
        return "закрывает " + (acc[0] if len(acc) == 1 else "и " + ", и ".join(acc[:-1]) + ", и " + acc[-1])
    if cov and miss:
        return f"{', '.join(acc)} закрывает, для {_gen(miss[0])} нужен отдельный продукт"
    return "не закрывает " + ", ".join({"почта": "почту"}.get(w, w) for w in miss)


def _gen(word: str) -> str:
    """Genitive of the common need words («почта» → «почты»)."""
    return {"почта": "почты", "файлы": "файлов", "рабочие станции": "рабочих станций", "серверы": "серверов"}.get(
        word, word)


def _covers_mail(line: dict) -> bool:
    title = f"{g(line, 'title', default='')} {g(line, 'category_path', 'category', default='')}"
    try:
        from app.catalog.needs import covers  # noqa: PLC0415  (the cover table of module A, read only)
        if covers("mail", title):
            return True
    except Exception:  # noqa: BLE001  module A not importable: the plain words
        pass
    return bool(re.search(r"почт|mail|exchange|спам|spam", title, re.IGNORECASE))


def _needs_mail(ctx: ToolContext, line_id: Any) -> bool:
    """The client's need is mail protection AND the source line is a mail product: its analogs must cover mail.
    (An analog of a backup line stays a backup line even when the client also spoke about mail.)"""
    words = " ".join(client_answers(ctx))
    try:
        from app.catalog.needs import text_cover  # noqa: PLC0415
        said = "почта" in text_cover(words)
    except Exception:  # noqa: BLE001
        said = bool(re.search(r"почт|mail|exchange", words, re.IGNORECASE))
    if not said:
        return False
    get_line = getattr(ctx.catalog, "get_line", None)
    if not callable(get_line):
        return False
    try:
        src = as_dict(get_line(str(line_id))) or {}
    except Exception:  # noqa: BLE001
        return False
    return bool(src) and _covers_mail(src)


def _find_analogs(a: dict, ctx: ToolContext) -> tuple[dict, str]:
    lid = _resolve_line(a.get("line_id"), ctx)
    qty = ctx.slot_updates.get("quantity") or ctx.dialog_slots.get("quantity")
    akw = {"quantity": int(qty)} if qty and _kw_ok(ctx.catalog.analogs, "quantity") else {}
    hits = ctx.catalog.analogs(str(lid), russian_only=bool(a.get("russian_only")), limit=5, **akw)
    need_mail = _needs_mail(ctx, lid)
    if need_mail:
        # a mail-protection need: an analog must cover mail (a workstation-only antivirus is not an analog of it)
        hits = [h for h in hits if _covers_mail(as_dict(h))]
    lines = [_line(h, ctx) for h in hits][:MAX_LINES]
    ofq = {str(g(as_dict(h), "line_id")): g(as_dict(h), "offer_for_quantity") for h in hits}
    auto = getattr(ctx.catalog, "auto_pick", None)
    for ln in lines:
        if not ln.get("priced") and not ln.get("price_from"):
            ln["price"] = "по запросу"
            continue
        if len(ctx.analog_cards) >= 3:
            continue
        if ln.get("new_buyer") is False and not wants_renewal(ctx):
            continue  # a line that sells only renewals or support is not an analog for a new buyer (no card)
        # the default position of a priced analog (new, 12 months, commercial) is shown as a card
        term = ctx.slot_updates.get("term_months", ctx.dialog_slots.get("term_months"))
        try:
            pr = {}
            if term not in (None, "") and callable(auto):
                # wave 12 (R04b item 4): the analog keeps the client's term («бессрочно»); a line without it says so
                try:
                    pr = as_dict(auto(ln["line_id"], qty, term_months=int(term)))
                except TypeError:
                    pr = {}
                if g(pr, "status") != "exact":
                    ln["term_absent"] = int(term)
                    pr = {}
            if not pr and ofq.get(ln["line_id"]) and qty:  # the catalog's own pick of the analog for the quantity
                pr = price_offer(ctx.catalog, str(ofq[ln["line_id"]]), int(qty))
            if g(pr, "status") != "exact":
                pr = as_dict(auto(ln["line_id"], qty) if callable(auto) else
                             ctx.catalog.pick_offer(ln["line_id"], quantity=qty))
        except Exception:  # an analog line the pick cannot handle: the line stays in the text only
            continue
        if g(pr, "status") == "exact" and g(pr, "offer") is not None:
            off = _offer(g(pr, "offer"), ctx)
            known = off["offer_id"] in ctx.picks
            _store_pick(ctx, pr, off)
            if not known and off["offer_id"] in ctx.picks:
                ctx.picks[off["offer_id"]]["candidate"] = True
            ln["offer_id"] = off["offer_id"]
            ctx.analog_cards.append(off["offer_id"])
    data: dict = {"lines": lines}
    get_line = getattr(ctx.catalog, "get_line", None)
    if callable(get_line):
        try:
            src = get_line(str(lid))
        except Exception:  # optional method
            src = None
        if src is not None:
            data["source_line"] = _line(src, ctx)
            if data["source_line"].get("russian"):
                data["hint"] = ("Исходный продукт сам российский: скажи это первым, с source_id "
                                f"{data['source_line'].get('source_id')}.")
    if not lines:
        data["hint"] = (data.get("hint", "") + " Аналогов в каталоге нет. Скажи это прямо или предложи менеджера.").strip()
    return data, f"{len(lines)} аналогов" + (" (российские)" if a.get("russian_only") else "")


def _kb_search(a: dict, ctx: ToolContext) -> tuple[dict, str]:
    q = (a.get("query") or "").strip()
    if not q:
        raise ToolArgError("query обязателен")
    entries = []
    added = getattr(ctx.store, "kb_added_search", None)
    from app.agent import aftersale  # noqa: PLC0415
    vendor = aftersale.vendor_of(ctx.catalog, f"{q} {ctx.client_text or ''}") if callable(added) else None
    for e in (added(q, k=2, threshold=0.45, vendor=vendor) if callable(added) else []):
        sid = f"kbm:{e['id']}"
        title = aftersale.kbm_title(e)
        ctx.seen.add_source(sid, title, None)
        ctx.seen.add_words(e["answer"])
        ctx.seen.add_words(e["question"])
        ctx.seen.add_known_money(e["answer"])  # wave 15: the manager's amounts are known data
        entries.append({"source_id": sid, "title": title, "question": e["question"], "text": e["answer"][:700]})
    try:
        hits = ctx.kb.search(q, k=3) or []
    except Exception:  # FTS syntax errors on punctuation: retry with words only
        hits = ctx.kb.search(re.sub(r"[^\w\s]", " ", q), k=3) or []
    for raw in hits:
        d = as_dict(raw)
        eid = str(g(d, "id", "entry_id", "slug"))
        sid = f"kb:{eid}"
        page = g(d, "kind") == "page"
        title = g(d, "title", "question", default=eid)
        ctx.seen.add_source(sid, g(d, "source_title", default=title), g(d, "source_url", "url"))
        ctx.seen.add_words(g(d, "text", "answer"))
        ctx.seen.add_words(title)
        e = {"source_id": sid, "title": title, "text": (g(d, "text", "answer", default="") or "")[:700]}
        if page:
            e["kind"] = "цитата страницы"
        if g(d, "handoff"):
            e["handoff"] = True
        entries.append(e)
    if entries:
        ctx.kb_found = True
    if entries and entries[0].get("handoff"):
        # only the best entry decides: a weaker «manager» entry next to a real answer does not hand the dialog over
        return {"entries": entries, "hint": "Лучшая запись говорит, что тему решает менеджер: ответь по ней; "
                                            "handoff — только если это тендер, документы, особые условия, нет цены "
                                            "или нет в каталоге."}, f"{len(entries)} записей, нужен менеджер"
    if not entries:
        ctx.kb_miss = True
        kb_log = getattr(ctx.kb, "log_unanswered", None)
        if callable(kb_log):
            kb_log(ctx.dialog_id, q)
        else:
            ctx.store.log_unanswered(ctx.dialog_id, q)
        return {"entries": [], "hint": "В базе знаний ответа нет. Не выдумывай: скажи, что точного ответа нет, задай "
                                       "один уточняющий вопрос, если он поможет, и поставь confidence=low — сервер "
                                       "предложит клиенту оператора. handoff из-за этого не вызывай."}, "0 записей"
    if any(e.get("kind") for e in entries) and not any(not e.get("kind") for e in entries):
        return {"entries": entries, "hint": "Это цитаты страниц справки: ответь коротко по цитате и дай источник в "
                                            "sources."}, f"{len(entries)} цитат страниц"
    return {"entries": entries}, f"{len(entries)} записей"


# «на N …» (accusative) and «для N …» (genitive): forms after 1, after 2-4, after 5+ (11-14 count as 5+)
UNIT_WORDS = {
    "users": {"на": ("пользователя", "пользователя", "пользователей"),
              "для": ("пользователя", "пользователей", "пользователей")},
    "nodes": {"на": ("узел", "узла", "узлов"), "для": ("узла", "узлов", "узлов")},
    "units": {"на": ("место", "места", "мест"), "для": ("места", "мест", "мест")},
}


def _plural(n: int, forms: tuple[str, str, str]) -> str:
    n10, n100 = n % 10, n % 100
    if n10 == 1 and n100 != 11:
        return forms[0]
    if 2 <= n10 <= 4 and not 12 <= n100 <= 14:
        return forms[1]
    return forms[2]


def covers_text(offer: dict, pick: dict | None) -> str | None:
    """What one priced position covers, by code: «пакет на 50 пользователей» (a pack price) or «для 30 узлов»
    (a per-seat price), None when the pick has no covers."""
    pick = pick or {}
    cov = pick.get("covers")
    try:
        cov = int(cov) if cov not in (None, "") else None
    except (TypeError, ValueError):
        cov = None
    if not cov:
        return None
    words = UNIT_WORDS.get(str(g(offer, "band_unit", default="units")), UNIT_WORDS["units"])
    if g(offer, "price_unit") == "per_pack":
        from app.agent.why import unit_word  # noqa: PLC0415
        own = unit_word(offer, cov)  # wave 12: the offer's own word («50 ПК»), not the guessed band unit
        return f"пакет на {cov} {own or _plural(cov, words['на'])}"
    return f"для {cov} {_plural(cov, words['для'])}"


def kp_rows(ctx: ToolContext, items: list) -> list[dict]:
    """Build КП rows ONLY from the priced picks stored for this dialog. Raises ToolArgError."""
    rows = []
    for it in items[:20]:
        req_q = None
        if isinstance(it, dict):
            oid = str(it.get("offer_id") or "").strip()
            req_q = it.get("quantity")
        else:
            oid = str(it).strip()
        pick = ctx.picks.get(oid)
        if not pick or pick.get("total") in (None, ""):
            raise ToolArgError(f"{oid}: нет посчитанной позиции. Сначала pick_offer или price_offer, потом kp_draft")
        if req_q not in (None, ""):
            try:
                req_q = int(req_q)
            except (TypeError, ValueError):
                raise ToolArgError("quantity: целое число")
            if req_q not in (pick.get("quantity"), pick.get("covers")):
                raise ToolArgError(f"{oid}: количество {req_q} отличается от посчитанного {pick.get('quantity')}. "
                                   f"Сначала price_offer(offer_id, quantity={req_q})")
        off = ctx.catalog.get_offer(oid)
        if off is None:
            raise ToolArgError(f"offer_id {oid} нет в каталоге")
        d = as_dict(off)
        price = Decimal(str(pick["unit_price"]))
        feed_price = _q(g(d, "price"))
        if feed_price is None or feed_price != price:
            raise ToolArgError(f"{oid}: цена в каталоге изменилась, пересчитай через price_offer")
        note = covers_text(d, pick) if g(d, "price_unit") == "per_pack" else None
        rows.append({"offer_id": oid, "article": g(d, "article") or f"ID Store {oid}",
                     "name": g(d, "display_name", "name"), "quantity": int(pick["quantity"]),
                     "price": price, "total": Decimal(str(pick["total"])), "covers": pick.get("covers"),
                     "note": f"{int(pick['quantity'])} шт. ({note})" if note else None})
    cent = Decimal("0.01")
    stored = sum((r["total"] for r in rows), Decimal(0)).quantize(cent)
    computed = sum((r["price"] * r["quantity"] for r in rows), Decimal(0)).quantize(cent)
    if stored != computed or any((r["price"] * r["quantity"]).quantize(cent) != r["total"].quantize(cent) for r in rows):
        raise ToolArgError(f"итог КП {computed} не равен сумме посчитанных позиций {stored}: КП не собран")
    return rows


ELECTRONIC_TERM = "от 5 минут до 30 рабочих дней, точный срок указан на карточке товара"


def electronic_term(kb: Any) -> str:
    """The shop rule of the knowledge base entry electronic_delivery_time («от 5 минут до 30 рабочих дней, …»)."""
    for e in getattr(kb, "entries", None) or []:
        if isinstance(e, dict) and e.get("id") == "electronic_delivery_time":
            m = re.search(r"Срок доставки электронных лицензий\s*[—-]\s*([^.]+)", " ".join(str(e.get("answer")).split()))
            if m:
                return m.group(1).strip()
    return ELECTRONIC_TERM


def kp_delivery(ctx: ToolContext, rows: list[dict]) -> str:
    """The КП delivery row from the feed (Offer.delivery_text) and, for electronic delivery, the knowledge base
    rule; «уточнит менеджер» only for a physical delivery."""
    kinds = []
    for r in rows:
        d = as_dict(ctx.catalog.get_offer(str(r["offer_id"]))) or {}
        txt = g(d, "delivery_text") or ("электронная" if g(d, "delivery") == "electronic" else
                                        "физическая (коробка, диск, доставка)" if g(d, "delivery") == "physical" else None)
        if txt and txt not in kinds:
            kinds.append(txt)
    parts = []
    for k in kinds:
        parts.append(f"электронная поставка, {electronic_term(ctx.kb)}" if k.startswith("электрон")
                     else f"{k}, срок уточнит менеджер")
    return "; ".join(parts) or "уточнит менеджер"


def build_kp_draft(ctx: ToolContext, rows: list[dict], client: str | None = None) -> str:
    """Write the КП draft of checked rows (kp_rows or spec.kp_rows), store it, set ctx.kp_url. Returns the КП id."""
    from app.kp.kp import today_msk  # noqa: PLC0415  (batch 2, G: Moscow time, not the server's zone)
    valid = today_msk() + dt.timedelta(days=5)
    coupon = (ctx.dialog_slots.get("coupon") or ctx.slot_updates.get("coupon")) or None
    # wave 14: no payment terms of our own («100% предоплата» had no source); the КП says «уточнит менеджер»
    args = (rows, client, None, kp_delivery(ctx, rows), valid)
    # the 5 % coupon of the dialog (once, never two): the builder adds the row «Скидка 5 % по купону» in Decimal
    path = ctx.kp_builder(*args, discount={"percent": COUPON_PERCENT, "code": coupon}) if coupon else ctx.kp_builder(*args)
    kp_id = ctx.store.add_kp(ctx.dialog_id, str(path), rows)
    ctx.kp_url = kp_link(ctx.store, kp_id)
    ctx.kp_offer_ids = [r["offer_id"] for r in rows]
    return kp_id


def proposal_shown(ctx: ToolContext) -> bool:
    """The previous agent message showed a proposal: cards or a checked list (table)."""
    msgs = getattr(ctx.store, "messages", None)
    if not callable(msgs):
        return False
    try:
        rows = msgs(ctx.dialog_id)
    except Exception:  # noqa: BLE001
        return False
    last = next((m for m in reversed(rows) if m.get("role") in ("assistant", "manager")), None)
    if not last:
        return False
    meta = last.get("meta") or {}
    rd = meta.get("rendered") or {}
    return bool(meta.get("cards") or (isinstance(rd, dict) and (rd.get("cards") or rd.get("table") or rd.get("spec"))))


def _price_kp_items(a: dict, ctx: ToolContext) -> None:
    """Wave 19 (r-101912): a КП asked before the client's yes names the offers the model chose («410137 × 19»). They
    are priced by code as picks of this turn, so a deadline or a checker stop answers with these cards and the
    consent question, never with the operator text."""
    qty = ctx.slot_updates.get("quantity") or ctx.dialog_slots.get("quantity")
    if not qty:
        return
    for it in (a.get("items") or [])[:3]:
        oid = str(it.get("offer_id") if isinstance(it, dict) else it or "").strip()
        if not oid or (oid in ctx.picks and not ctx.picks[oid].get("candidate")):
            continue
        ctx.picks.pop(oid, None)  # a search hint becomes the model's own pick
        try:
            _priced_view(price_offer(ctx.catalog, oid, int(qty), quantity_unit(ctx, qty)), ctx)
        except Exception:  # noqa: BLE001  the refusal of the КП stays the answer of the tool
            continue


def _kp_draft(a: dict, ctx: ToolContext) -> tuple[dict, str]:
    from app.agent.policy import TENDER_RE  # noqa: PLC0415
    if TENDER_RE.search(ctx.client_text or ""):
        raise ToolArgError("закупка по тендеру или конкурентной процедуре: КП клиенту не делай, вызови handoff "
                           "(code=tender); черновик КП, если он уже есть, менеджер увидит в сводке")
    from app.agent.choice import kp_consent  # noqa: PLC0415
    # wave 12 (R04b item L): whole words only; a yes counts only after a shown proposal, never a question or a
    # discount ask («ADMIN90 даёт 90 %», «Сделаете скидку 10 %?» built a КП before)
    if not ctx.consent and kp_consent(ctx.client_text or "", proposal_shown(ctx)) not in ("explicit", "consent"):
        _price_kp_items(a, ctx)
        raise ToolArgError("клиент ещё не согласился на КП: сначала спроси его согласие (одним коротким вопросом)")
    items = a.get("items") or []
    if not items:
        raise ToolArgError("items: нужен список offer_id")
    rows = kp_rows(ctx, items)
    kp_id = build_kp_draft(ctx, rows, a.get("client") or None)
    coupon = (ctx.dialog_slots.get("coupon") or ctx.slot_updates.get("coupon")) or None
    return {"status": "draft", "positions": len(rows), "coupon_5": bool(coupon),
            "note": "Черновик КП передан менеджеру на проверку. Ссылку покажет виджет."}, f"КП {kp_id}, {len(rows)} поз."


NEG_REASON_RE = re.compile(r"\b(не\s+(требуется|нужн\w*|надо|обязательн\w*)|нет\s+необходимости|не\s+требует)",
                           re.IGNORECASE)


def shown_offer_ids(store: Any, dialog_id: str) -> set[str]:
    """Offer ids that an answer of this dialog showed to the client as cards."""
    try:
        return {str(c) for m in store.messages(dialog_id) if m["role"] == "assistant"
                for c in (m.get("meta") or {}).get("cards") or []}
    except Exception:  # a store with no messages method
        return set()


_TERM_WORDS = {0: "бессрочная", 12: "1 год", 24: "2 года", 36: "3 года"}
_KIND_WORDS = {"new": "новая лицензия", "renewal": "продление", "upgrade": "обновление", "support": "техподдержка",
               "subscription": "подписка", "crossgrade": "cross-grade"}
_ORG_WORDS = {"commercial": "коммерческая организация", "academic": "образовательная организация",
              "government": "государственная организация", "nonprofit": "некоммерческая организация",
              "home": "для дома"}
REJECT_RE = re.compile(r"(?:\bне|\bбез|\bкроме|не\s+подход\w*|не\s+нуж\w*|откаж\w*\s+от|убер\w*)\s+([a-zа-яё][\w.-]{3,})",
                       re.IGNORECASE)


def _rub(x: Any) -> str:
    try:
        v = Decimal(str(x)).quantize(Decimal("0.01"))
    except (InvalidOperation, TypeError, ValueError):
        return str(x)
    whole, frac = f"{v:.2f}".split(".")
    whole = f"{int(whole):,}".replace(",", " ")
    return f"{whole} ₽" if frac == "00" else f"{whole},{frac} ₽"


def rejected_offers(picks: dict, client_msgs: list[str]) -> set[str]:
    """Offers the client turned down: a later client word «не X», «без X», «кроме X» where X starts a word of the
    offer name (Cyrillic and Latin forms: «не касперский» rejects «Kaspersky …»)."""
    try:
        from app.catalog.search import cyr2lat  # noqa: PLC0415
    except Exception:  # module A not importable
        cyr2lat = None
    words = []
    for t in client_msgs or []:
        for m in REJECT_RE.finditer(t or ""):
            w = m.group(1).lower().replace("ё", "е")
            if w in ("нужно", "надо", "важно", "знаю", "сейчас", "могу", "можем", "было", "будет", "очень", "только"):
                continue
            words += [w[:5]] + ([cyr2lat(w)[:5]] if cyr2lat and re.match(r"[а-я]", w) else [])
    if not words:
        return set()
    out = set()
    for oid, p in picks.items():
        name = str(p.get("name") or "").lower().replace("ё", "е")
        toks = re.findall(r"[a-zа-я0-9]{4,}", name)
        if any(t.startswith(w) for w in words for t in toks if len(w) >= 4):
            out.add(str(oid))
    return out


def handoff_summary(slots: dict, picks: dict, reason: str, model_summary: str = "",
                    last_client: str = "", seen: Seen | None = None, shown: set | None = None, *,
                    code: str | None = None, client_msgs: list[str] | None = None, kp: dict | None = None) -> str:
    """Summary for the manager in plain Russian sentences: the reason, what the client needs NOW (the positions the
    client turned down go to a separate line), what was offered with totals, the open question, the КП draft."""
    from app.agent.policy import HANDOFF_LABELS  # noqa: PLC0415
    label = HANDOFF_LABELS.get(code or "", "")
    why = reason.strip().rstrip(".") if reason else ""
    head = (label[:1].upper() + label[1:]) if label else ""
    if head and why and label and label in why.lower():  # «клиент просит оператора (кнопка)»: said once
        lines = [f"Причина: {why[:1].upper() + why[1:]}."]
    else:
        lines = [f"Причина: {head}{(' (' + why + ')') if why and why.lower() != label else ''}." if head
                 else f"Причина: {why or 'нужен менеджер'}."]
    need = slots.get("need")
    parts = []
    if slots.get("quantity"):
        parts.append(f"на {slots['quantity']}")
    if slots.get("term_months") not in (None, ""):
        try:
            tm = int(slots["term_months"])
            parts.append(_TERM_WORDS.get(tm, f"{tm} мес."))
        except (TypeError, ValueError):
            pass
    if slots.get("license_kind"):
        parts.append(_KIND_WORDS.get(str(slots["license_kind"]), str(slots["license_kind"])))
    if slots.get("org_type") and slots.get("org_type") != "commercial":
        parts.append(_ORG_WORDS.get(str(slots["org_type"]), str(slots["org_type"])))
    if slots.get("platform"):
        parts.append(f"платформа {slots['platform']}")
    if slots.get("legal_form"):
        parts.append(str(slots["legal_form"]))
    if slots.get("budget"):
        parts.append(f"бюджет {slots['budget']}")
    rejected = rejected_offers(picks, client_msgs or [])
    offered = {k: v for k, v in picks.items() if (shown is None or str(k) in shown) and str(k) not in rejected}
    considered = {k: v for k, v in picks.items() if k not in offered and str(k) not in rejected}
    now = need or (next(iter(offered.values()), {}).get("name") if offered else None)
    lines.append("Клиенту нужно сейчас: " + (now or "задача не названа") + (", " + ", ".join(parts) if parts else "") + ".")

    def row(oid: str, p: dict) -> str:
        cov = f", покрывает {p['covers']}" if p.get("covers") else ""
        return (f"{p.get('name') or oid} (ID Store {oid}): {p.get('quantity')} шт. × {_rub(p.get('unit_price'))} = "
                f"{_rub(p.get('total'))}{cov}")
    if offered:
        rows = [row(o, p) for o, p in list(offered.items())[-6:]]
        lines.append("Предложено: " + "; ".join(rows) + ".")
    elif seen is not None and seen.offer_ids and not considered:
        lines.append("Кандидаты (ID Store): " + ", ".join(sorted(seen.offer_ids)[:8]) + ".")
    if considered:
        lines.append("Рассмотрено, клиенту не показано: " + "; ".join(
            row(o, p) for o, p in list(considered.items())[-4:]) + ".")
    if rejected:
        lines.append("Клиент отказался от: " + "; ".join(str((picks.get(o) or {}).get("name") or o)
                                                         for o in sorted(rejected)) + ".")
    open_q = open_question(client_msgs or [], last_client)
    if open_q:
        lines.append(f"Открытый вопрос клиента: «{' '.join(open_q.split())[:300]}».")
    if kp:
        lines.append(f"Черновик КП для менеджера: {kp.get('url')} ({kp.get('n')} поз.), клиенту не отправлен.")
    if model_summary:
        lines.append(f"Сводка агента: {' '.join(model_summary.split())[:500]}")
    return "\n".join(lines)


ACK_RE = re.compile(r"^\W*(?:да|ок|ok|окей|хорошо|отлично|спасибо|согласен|согласна|подходит|давайте|го)\b|"
                    r"подготов\w*\s+кп|оформ\w*\s+кп|^\W*кп\W*$|позвать\s+оператора|^\W*(?:оператор|человек)\W*$",
                    re.IGNORECASE)


def open_question(client_msgs: list[str], last_client: str = "") -> str:
    """The last real question of the client: never a consent or an ack («да, подготовьте КП», «позвать оператора»).
    A message with «?» wins; else the newest message that is not an ack."""
    msgs = [m for m in list(client_msgs or []) + ([last_client] if last_client and (not client_msgs or
                                                                                     client_msgs[-1] != last_client)
                                                   else []) if m and m.strip()]
    real = [m for m in msgs if not (ACK_RE.search(m) and len(re.findall(r"\w+", m)) <= 8)]
    return next((m for m in reversed(real) if "?" in m), None) or (real[-1] if real else "")


def kp_link(store: Any, kp_id: str) -> str:
    """The signed link of a КП (memory.DialogStore.kp_url); a store with no signing gives the plain path."""
    fn = getattr(store, "kp_url", None)
    try:
        return fn(kp_id) if callable(fn) else f"/kp/{kp_id}.pdf"
    except Exception:  # noqa: BLE001
        return f"/kp/{kp_id}.pdf"


def dialog_kp(store: Any, dialog_id: str) -> dict | None:
    """The newest КП draft of the dialog: {url, n} or None."""
    fn = getattr(store, "kps", None)
    if not callable(fn):
        return None
    try:
        rows = [k for k in fn() if k.get("dialog_id") == dialog_id]
    except Exception:  # optional
        return None
    if not rows:
        return None
    k = rows[0]  # newest first
    full = getattr(store, "get_kp", None)
    items = (full(k["id"]) or {}).get("items") if callable(full) else k.get("items")
    try:
        n = len(json.loads(items)) if isinstance(items, str) else len(items or [])
    except (TypeError, ValueError):
        n = 0
    return {"url": kp_link(store, k["id"]), "n": n}


DOC_WORD_RE = re.compile(r"документ|договор|спецификац|гарантийн\w*\s+письм|счет[\s-]*фактур|счёт[\s-]*фактур",
                         re.IGNORECASE)


def client_said(ctx: ToolContext, code: str | None) -> bool:
    """The client's own messages hold the trigger of a hand-off reason (tender, documents, special terms)."""
    from app.agent.policy import BIG_TERMS_RE, DOCS_RE, TENDER_RE, discount_ask  # noqa: PLC0415
    texts = " ".join(client_answers(ctx))
    if code == "tender":
        from app.agent.policy import PROCUREMENT_RE  # noqa: PLC0415
        return bool(TENDER_RE.search(texts) or PROCUREMENT_RE.search(texts))
    if code == "documents":
        return bool(DOCS_RE.search(texts) or DOC_WORD_RE.search(texts))
    if code == "special_terms":
        return bool(discount_ask(texts) or BIG_TERMS_RE.search(texts) or ctx.over_band)
    return True


def priced_in_turn(ctx: ToolContext) -> list[str]:
    """Offers that this turn priced exactly (picks and priced analogs), when no result of the turn was «no price»."""
    if {"no_price", "no_price_line"} & set(ctx.statuses):
        return []
    ids = list(dict.fromkeys(list(ctx.turn_exact) + list(ctx.analog_cards)))
    return [o for o in ids if (ctx.picks.get(o) or {}).get("total") not in (None, "")]


def handoff_rejected(ctx: ToolContext, code: str | None) -> str | None:
    """Why code rejects a hand-off the model asked for (wave 8, item 5), or None."""
    if code in ("tender", "documents", "special_terms") and not client_said(ctx, code):
        return ("клиент не называл эту причину (тендер, документы, особые условия): не передавай диалог по ней, "
                "ответь по данным каталога")
    if code == "no_price" and priced_in_turn(ctx):
        return ("в результатах этого хода есть позиции с ценой: покажи их карточками (cards), «нет цены» не пиши; "
                "handoff no_price только когда у нужной позиции нет цены")
    return None


def named_priced_lines(ctx: ToolContext) -> list[str]:
    """Titles of priced lines that a tool of this dialog returned and whose vendor is the vendor the client named."""
    fn, gl = getattr(ctx.catalog, "vendor_known", None), getattr(ctx.catalog, "get_line", None)
    if not callable(fn) or not callable(gl):
        return []
    try:
        hit = as_dict(fn(ctx.client_text or ""))
    except Exception:  # noqa: BLE001  optional catalog method
        return []
    vendor = str(g(hit, "vendor", default="") or "") if hit else ""
    if not vendor:
        return []
    # a product word of the client that no tool returned («Kaspersky Quantum Shield»): the absence hand-off stays
    vocab = {str(v).lower() for v in ctx.seen.vocab}
    matched = str(g(hit, "matched", default="") or "").lower()
    words = [w for w in re.findall(r"[a-z][a-z0-9.+-]{2,}", (ctx.client_text or "").lower()) if w != matched]
    if any(w not in vocab for w in words):
        return []
    out = []
    for lid in sorted(ctx.seen.line_ids):
        try:
            ln = as_dict(gl(lid))
        except Exception:  # noqa: BLE001
            continue
        if ln and str(g(ln, "vendor", default="")) == vendor and int(g(ln, "n_priced", default=0) or 0) > 0:
            out.append(str(g(ln, "title", default=lid)))
    return out


def _handoff(a: dict, ctx: ToolContext) -> tuple[dict, str]:
    reason = (a.get("reason") or "").strip() or "нужен менеджер"
    from app.agent.policy import wants_operator  # noqa: PLC0415
    if a.get("code") == "client_request" and not wants_operator(ctx.client_text or ""):
        # the code «client_request» only when the client really asks for a person (wave 7)
        raise ToolArgError("клиент не просил оператора; ответь по данным каталога")
    if NEG_REASON_RE.search(reason):
        raise ToolArgError("причина говорит, что менеджер не нужен: не передавай диалог, ответь клиенту сам")
    code = a.get("code") if a.get("code") in HANDOFF_CODES else reason_code(reason, ctx.client_text)
    if code == "not_in_catalog" and reason_code("not_in_catalog нет в каталоге", ctx.client_text) != code:
        code = "low_confidence"  # wave 16: a shop-procedure question with no answer is no «нет в каталоге»
    bad = handoff_rejected(ctx, code)
    if bad:
        raise ToolArgError(bad)
    if code == "not_in_catalog":
        found = named_priced_lines(ctx)
        if found:
            # wave 19 (r-102713): «касперский в школу» → the search found priced Kaspersky lines; a missing count of
            # computers is a clarifying question, never «нет в каталоге» + a hand-off
            raise ToolArgError("в каталоге есть линейки с ценой для того, что назвал клиент ("
                               + "; ".join(found[:3]) + "): не передавай как «нет в каталоге». Покажи эти позиции "
                               "или задай ОДИН уточняющий вопрос о недостающем (например, сколько компьютеров)")
    if code == "low_confidence" and KB_MISS_RE.search(reason):
        # the shop owner: close what can be closed; a knowledge-base gap is an operator OFFER, not a hand-off
        raise ToolArgError("пробел в базе знаний — не причина передачи: ответь клиенту, что точного ответа нет, "
                           "задай уточняющий вопрос, если он поможет, и поставь confidence=low (сервер предложит "
                           "оператора кнопкой)")
    if code == "special_terms":
        from app.agent.policy import DOCS_RE, TENDER_RE, discount_ask  # noqa: PLC0415
        ask = discount_ask(ctx.client_text)
        if ask and not ask["big"] and not TENDER_RE.search(ctx.client_text) and not DOCS_RE.search(ctx.client_text):
            # the shop owner: a plain discount or deferral ask is served here (the server adds the 5 % coupon)
            raise ToolArgError("простую просьбу о скидке или отсрочке не передавай: сервер сам предложит купон 5 % "
                               "и кнопку оператора; ответь по товару")
    summary = handoff_summary({**ctx.dialog_slots, **{k: v for k, v in ctx.slot_updates.items() if v is not None}},
                              ctx.picks, reason, (a.get("summary") or "").strip(), ctx.client_text, ctx.seen,
                              shown_offer_ids(ctx.store, ctx.dialog_id), code=code, client_msgs=client_answers(ctx),
                              kp=dialog_kp(ctx.store, ctx.dialog_id))
    ctx.store.set_status(ctx.dialog_id, "handoff", reason=reason, summary=summary, code=code)
    ctx.handoff = {"reason": reason, "summary": summary, "code": code,
                   "model_summary": (a.get("summary") or "").strip()}
    return {"status": "queued", "note": "Диалог в очереди менеджера. Скажи клиенту, что менеджер ответит здесь."}, reason


PAGE_FACT_KINDS = ("delivery", "buyer", "licensing", "requirements")
PAGE_SOURCE_TITLE = "Карточка товара на Store"


async def _product_page(a: dict, ctx: ToolContext) -> tuple[dict, str]:
    """Snippets and facts of the product page; each with a source id that renders as «Карточка товара на Store»."""
    if ctx.pages is None:
        raise ToolArgError("карточки товаров не подключены: ответь по каталогу и базе знаний")
    question = (a.get("question") or ctx.client_text or "").strip()
    url = (a.get("url") or "").strip()
    oid = str(a.get("offer_id") or "").strip()
    if oid:
        off = ctx.catalog.get_offer(oid)
        if off is None:
            raise ToolArgError(f"offer_id {oid} нет в каталоге")
        url = g(as_dict(off), "url", "shop_url") or url
    from app.pages import is_allowed_url  # noqa: PLC0415
    if not url or not is_allowed_url(url):
        raise ToolArgError("нужен offer_id из каталога или ссылка на товар store.softline.ru")
    key = oid or re.sub(r"[^\w-]", "", url.rstrip("/").rsplit("/", 1)[-1])[:40]
    page, late = await ctx.pages.get(url)
    if page is None:
        ctx.page_miss = True
        sid = f"card:{key}"
        ctx.seen.add_source(sid, PAGE_SOURCE_TITLE, url)
        fn = getattr(ctx.pages, "reason", None)
        why = ("timeout" if late else None) or (fn(url) if callable(fn) else None) or "no_page"
        # batch 2, H: a page that did not open is never a technical message to the client
        return {"status": "unavailable", "available": False, "reason": why, "source_id": sid,
                "hint": "не говори клиенту о сбое; ответь по каталогу и базе знаний; ссылку на карточку дай как "
                        "источник (source_id в sources); оператора предлагай, только если каталог не отвечает на "
                        "вопрос; не называй сроки и условия от себя."}, \
            f"карточка недоступна ({why})"
    snippets, facts = [], []
    for i, sn in enumerate(page.answer_snippets(question, k=3) or []):
        sid = f"card:{key}-s{i}"
        ctx.seen.add_source(sid, PAGE_SOURCE_TITLE, sn.url)
        ctx.seen.add_quote(sn.text)
        snippets.append({"source_id": sid, "section": sn.section, "text": sn.text[:500]})
    for i, f in enumerate(f for f in page.facts() if f.kind in PAGE_FACT_KINDS):
        sid = f"card:{key}-f{i}"
        ctx.seen.add_source(sid, PAGE_SOURCE_TITLE, f.url)
        ctx.seen.add_quote(f.text)
        facts.append({"source_id": sid, "kind": f.kind, "text": f.text})
    data = {"status": "ok", "title": page.title, "snippets": snippets, "facts": facts[:8],
            "rules": "Цитируй текст карточки как есть и дай source_id в sources. Если на карточке два разных срока "
                     "доставки — назови оба, как на карточке. Цену и артикул бери только из каталога."}
    if getattr(page, "stale", False):
        data["note"] = "копия карточки из кэша, сайт сейчас не ответил"
    return data, f"карточка: {len(snippets)} фрагментов, {len(facts)} фактов"


HANDLERS = {"catalog_search": _catalog_search, "lookup_list": _lookup_list, "line_variants": _line_variants,
            "pick_offer": _pick_offer, "price_offer": _price_offer, "need_variants": _need_variants,
            "find_analogs": _find_analogs, "kb_search": _kb_search, "kp_draft": _kp_draft, "handoff": _handoff,
            "product_page": _product_page}
_ASYNC = {"product_page"}

# tools whose handler may block on SQLite or files; the catalog calls run in a thread.
_THREADED = {"catalog_search", "lookup_list", "line_variants", "pick_offer", "price_offer", "need_variants",
             "find_analogs", "kb_search"}


async def run_tool(name: str, args: dict, ctx: ToolContext) -> ToolResult:
    """Run one tool; errors become a JSON error for the model, never an exception."""
    t0 = time.monotonic()
    handler = HANDLERS.get(name)
    ctx.tools_used.append(name)
    for x in [args or {}] + [i for i in ((args or {}).get("items") or []) if isinstance(i, dict)]:
        try:
            if x.get("quantity") not in (None, ""):
                ctx.qty_args.add(int(x["quantity"]))
        except (TypeError, ValueError, AttributeError):
            pass
    try:
        if handler is None:
            raise ToolArgError(f"нет инструмента {name}; есть: {', '.join(TOOL_NAMES)}")
        if name in _ASYNC:
            data, summary = await handler(args or {}, ctx)
        elif name in _THREADED:
            # Catalog I/O in a thread; the Seen updates inside the handler touch only this
            # dialog's objects, and a dialog runs one turn at a time.
            data, summary = await asyncio.to_thread(handler, args or {}, ctx)
        else:
            data, summary = handler(args or {}, ctx)
        ok = True
    except ToolArgError as e:
        data, summary, ok = {"error": str(e)}, f"ошибка: {e}", False
    except Exception as e:  # a bug in a port must not kill the turn
        data, summary, ok = {"error": f"сбой инструмента: {type(e).__name__}: {e}"}, f"сбой: {type(e).__name__}", False
    return ToolResult(content=_dump(data), summary=summary[:200], ms=int((time.monotonic() - t0) * 1000), ok=ok)
