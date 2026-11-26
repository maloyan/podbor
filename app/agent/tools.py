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
from app.agent.ports import as_dict

MAX_LINES = 8
MAX_OFFERS = 12
MAX_CHARS = 6000
SLOT_KEYS = ("edition", "license_kind", "term_months", "org_type", "band")
CONSENT_RE = re.compile(r"\b(да|давай|согла|оформ|подготов|сдела|ок\b|ok\b|хорошо|кп\b|коммерческ|выстав|берем|берём|устраива)",
                        re.IGNORECASE)
REESTR_URL = "https://reestr.digital.gov.ru/reestr/"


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
        "name": "handoff",
        "description": "Передать диалог менеджеру: особые условия, скидки, отсрочка, госзакупки, нет цены, нет в "
                       "каталоге, вопрос вне базы знаний.",
        "parameters": {"type": "object", "properties": {
            "reason": _str_schema("короткая причина"),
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
    statuses: list = field(default_factory=list)      # statuses of priced results of this turn
    absent_families: set = field(default_factory=set) # family (or line) ids where a client value is absent
    kp_offer_ids: list = field(default_factory=list)  # rows of the КП built in this turn
    tools_used: list = field(default_factory=list)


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
        src_title = g(d, "russian_source", default="признак российского ПО в каталоге")
        sid = f"ru:{lid}"
        m = re.search(r"https?://[^\s)»]+", src_title)
        url = g(d, "russian_url", "source_url") or (m.group(0) if m else REESTR_URL)
        ctx.seen.add_source(sid, f"{title}: {src_title}", url)
        out["russian_source"] = src_title
        out["source_id"] = sid
    if g(d, "need", "need_title"):
        out["need"] = g(d, "need", "need_title")
    return {k: v for k, v in out.items() if v is not None}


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
        ctx.seen.add_words(str(g(d, "edition")))
    out = {"offer_id": oid, "name": name, "edition": g(d, "edition"), "license_kind": g(d, "license_kind"),
           "term_months": g(d, "term_months"), "org_type": g(d, "org_type"),
           "band": _range(*band), "qty": _range(*qty),
           "price": _num(g(d, "price")), "price_unit": g(d, "price_unit"),
           "available": g(d, "available"), "source_id": f"offer:{oid}",
           "buyer": g(d, "buyer"), "buyer_note": g(d, "buyer_note"), "fuzzy": g(d, "fuzzy")}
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

def _catalog_search(a: dict, ctx: ToolContext) -> tuple[dict, str]:
    query = (a.get("query") or "").strip() or None
    cats = [int(c) for c in a.get("category_ids") or [] if str(c).lstrip("-").isdigit()] or None
    hits = ctx.catalog.search_lines(query, category_ids=cats, vendor=a.get("vendor") or None,
                                    russian_only=bool(a.get("russian_only")),
                                    priced_only=bool(a.get("priced_only")), limit=MAX_LINES)
    lines = [_line(h, ctx) for h in hits][:MAX_LINES]
    data: dict = {"lines": lines}
    if query:
        needs = [as_dict(n) for n in ctx.catalog.need_categories(query) or []]
        if needs:
            data["need_hits"] = [{"need": g(n, "need", "title"), "category_ids": g(n, "category_ids", default=[]),
                                  "questions": (g(n, "questions", default=[]) or [])[:3]} for n in needs[:3]]
            ctx.slot_updates.setdefault("need", data["need_hits"][0]["need"])
            ctx.slot_updates.setdefault("need_categories", data["need_hits"][0]["category_ids"])
    if not lines:
        data["hint"] = "Ничего не найдено. Расширь запрос (категория, вендор) или задай клиенту уточняющий вопрос."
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


def price_offer(catalog: Any, offer_id: str, quantity: int | None) -> dict:
    fn = getattr(catalog, "price_offer", None)
    if callable(fn):
        try:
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
                      "name": offer.get("name")}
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


def _priced_view(pr: dict, ctx: ToolContext, slots: dict | None = None) -> dict:
    status = g(pr, "status", default="no_match")
    offer = _offer(g(pr, "offer"), ctx)
    data = {"status": status, "offer": offer, "quantity": g(pr, "quantity"), "covers": g(pr, "covers"),
            "unit_price": _num(g(pr, "unit_price")), "total": _num(g(pr, "total")),
            "explain": g(pr, "explain"), "open_slots": g(pr, "open_slots", default=[]),
            "nearest": g(pr, "nearest", default={})}
    _register_nearest(data["nearest"], ctx)
    ctx.seen.add_number(data["quantity"])
    cands = [as_dict(c) for c in (g(pr, "candidates", default=[]) or [])][:4]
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
    elif status == "no_price":
        data["hint"] = "Цены нет в каталоге (цена по запросу). Покажи карточку и передай запрос менеджеру (handoff)."
    elif status in ("no_match", "quantity_out_of_band"):
        data["hint"] = ("Такого значения нет. В ЭТОМ ответе прямо скажи клиенту, чего нет (слово «нет»), и назови "
                        "реальные варианты из nearest. Ничего не придумывай.")
        for k, v in (slots or {}).items():
            if k in (data["nearest"] or {}):
                ctx.absent.append(f"{k}={v}")
        if status == "quantity_out_of_band":
            ctx.absent.append(f"quantity={data['quantity']}")
        elif not slots:
            ctx.absent.append("value")
    elif status == "ambiguous":
        sp = _split(pr)
        if sp:
            sp["candidates"] = cand_ids
            data["split_slot"], data["split_values"] = sp["slot"], sp["values"]
            ctx.split = sp
            for v in sp["values"]:
                ctx.seen.add_words(str(v))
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
        fuzzy = bool(g(d, "fuzzy")) or any(o.get("fuzzy") for o in offers)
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
                    pr = as_dict(ctx.catalog.pick_offer(lid, quantity=qty, **slots))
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
                ctx.seen.add_words(str(v))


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
    for vals in dims.values():
        for v in vals or []:
            ctx.seen.add_words(str(v))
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
            if k in vm["nearest"]:
                ctx.absent.append(f"{k}={v}")
                ctx.absent_families.add(_family_of(ctx, str(lid)))
        data["hint"] = "Значения из nearest в каталоге нет: скажи это клиенту прямо в этом ответе."
    # a word the client typed for this product (an edition such as «Standard») that no value of the family holds
    family_text = " ".join([json.dumps(dims, ensure_ascii=False), json.dumps(data["line"], ensure_ascii=False)]
                           + [o.get("name") or "" for o in offers]).lower()
    from app.agent.checker import COMMON_LATIN  # noqa: PLC0415
    title_words = set(re.findall(r"[a-z][a-z0-9+]{3,}", family_text))
    client_words = [w for w in re.findall(r"[A-Za-z][A-Za-z0-9+]{3,}", ctx.client_text) if w.lower() not in COMMON_LATIN]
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
                        "передай запрос менеджеру (handoff) со сводкой.")
    ctx.slot_updates.update({"line_id": str(lid), **slots})
    return data, f"{data['n_offers']} предложений, открыто: {', '.join(map(str, data['open_slots'])) or 'нет'}"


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
    pr = as_dict(ctx.catalog.pick_offer(str(lid), quantity=qty, **slots))
    data = _priced_view(pr, ctx, slots)
    status = data["status"]
    if status in ("ambiguous", "no_match"):
        ctx.bad_calls.add(key)
        ctx.n_bad += 1
    if status == "no_match" and slots:
        ctx.absent_families.add(_family_of(ctx, str(lid)))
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
    pr = price_offer(ctx.catalog, oid, qty)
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


def _need_variants(a: dict, ctx: ToolContext) -> tuple[dict, str]:
    cats = [int(c) for c in a.get("category_ids") or [] if str(c).lstrip("-").isdigit()]
    if not cats:
        raise ToolArgError("category_ids: нужен список id категорий из карты потребностей")
    qty = _qty_arg(a) or ctx.dialog_slots.get("quantity")
    slots = _clean_slots(a.get("slots"))
    if not ctx.dialog_slots.get("proposed") and int(ctx.dialog_slots.get("questions_asked", 0)) == 0:
        raise ToolArgError("сначала задай клиенту ОДИН уточняющий вопрос (инфраструктура: почтовый сервер, ОС, "
                           "облако или своё), потом need_variants")
    fn = getattr(ctx.catalog, "need_variants", None)
    if callable(fn):
        prs: list = []
        # defaults for a first purchase: a new licence for 1 year; relaxed when the catalog has no 2 such variants
        for kw in ({"license_kind": "new", "term_months": 12, **slots}, {"license_kind": "new", **slots}, slots):
            prs = [as_dict(r) for r in fn(cats, qty, n=2, **kw) or []]
            if len(prs) >= 2:
                break
    else:
        prs = _need_variants_local(ctx, cats, qty, slots)
    views = [_priced_view(pr, ctx) for pr in prs]
    ctx.variant_ids = [v["offer"]["offer_id"] for v in views if v.get("offer")]
    if qty:
        ctx.slot_updates["quantity"] = qty
    data: dict = {"variants": views}
    if len(views) < 2:
        data["hint"] = "Меньше двух вариантов с ценой: подбери второй через catalog_search + pick_offer."
    else:
        data["hint"] = ("Покажи ОБА варианта карточками в одном ответе, по строке причины на каждый, "
                        "со словами клиента.")
    return data, f"{len(views)} вариантов"


def _find_analogs(a: dict, ctx: ToolContext) -> tuple[dict, str]:
    lid = _resolve_line(a.get("line_id"), ctx)
    hits = ctx.catalog.analogs(str(lid), russian_only=bool(a.get("russian_only")), limit=5)
    lines = [_line(h, ctx) for h in hits][:MAX_LINES]
    for ln in lines:
        if not ln.get("priced") and not ln.get("price_from"):
            ln["price"] = "по запросу"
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
    for e in (added(q, k=2) if callable(added) else []):
        sid = f"kbm:{e['id']}"
        title = f"ответ менеджера от {e['date']}"
        ctx.seen.add_source(sid, title, None)
        ctx.seen.add_words(e["answer"])
        ctx.seen.add_words(e["question"])
        entries.append({"source_id": sid, "title": title, "question": e["question"], "text": e["answer"][:700]})
    try:
        hits = ctx.kb.search(q, k=3) or []
    except Exception:  # FTS syntax errors on punctuation: retry with words only
        hits = ctx.kb.search(re.sub(r"[^\w\s]", " ", q), k=3) or []
    for raw in hits:
        d = as_dict(raw)
        eid = str(g(d, "id", "entry_id", "slug"))
        sid = f"kb:{eid}"
        title = g(d, "title", "question", default=eid)
        ctx.seen.add_source(sid, g(d, "source_title", default=title), g(d, "source_url", "url"))
        ctx.seen.add_words(g(d, "text", "answer"))
        ctx.seen.add_words(title)
        e = {"source_id": sid, "title": title, "text": (g(d, "text", "answer", default="") or "")[:700]}
        if g(d, "handoff"):
            e["handoff"] = True
        entries.append(e)
    if any(e.get("handoff") for e in entries):
        return {"entries": entries, "hint": "По этой теме решает менеджер: ответь по записи и передай (handoff)."}, \
            f"{len(entries)} записей, нужен менеджер"
    if not entries:
        kb_log = getattr(ctx.kb, "log_unanswered", None)
        if callable(kb_log):
            kb_log(ctx.dialog_id, q)
        else:
            ctx.store.log_unanswered(ctx.dialog_id, q)
        return {"entries": [], "hint": "В базе знаний ответа нет. Не отвечай от себя: передай менеджеру (handoff)."}, \
            "0 записей"
    return {"entries": entries}, f"{len(entries)} записей"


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
        rows.append({"offer_id": oid, "article": g(d, "article") or f"ID Store {oid}",
                     "name": g(d, "display_name", "name"), "quantity": int(pick["quantity"]),
                     "price": price, "total": Decimal(str(pick["total"])), "covers": pick.get("covers")})
    cent = Decimal("0.01")
    stored = sum((r["total"] for r in rows), Decimal(0)).quantize(cent)
    computed = sum((r["price"] * r["quantity"] for r in rows), Decimal(0)).quantize(cent)
    if stored != computed or any((r["price"] * r["quantity"]).quantize(cent) != r["total"].quantize(cent) for r in rows):
        raise ToolArgError(f"итог КП {computed} не равен сумме посчитанных позиций {stored}: КП не собран")
    return rows


def _kp_draft(a: dict, ctx: ToolContext) -> tuple[dict, str]:
    if not CONSENT_RE.search(ctx.client_text or ""):
        raise ToolArgError("клиент ещё не согласился на КП: сначала спроси его согласие")
    items = a.get("items") or []
    if not items:
        raise ToolArgError("items: нужен список offer_id")
    rows = kp_rows(ctx, items)
    valid = dt.date.today() + dt.timedelta(days=5)
    path = ctx.kp_builder(rows, a.get("client") or None, "100% предоплата", "уточнит менеджер", valid)
    kp_id = ctx.store.add_kp(ctx.dialog_id, str(path), rows)
    ctx.kp_url = f"/kp/{kp_id}.pdf"
    ctx.kp_offer_ids = [r["offer_id"] for r in rows]
    return {"status": "draft", "positions": len(rows),
            "note": "Черновик КП передан менеджеру на проверку. Ссылку покажет виджет."}, f"КП {kp_id}, {len(rows)} поз."


NEG_REASON_RE = re.compile(r"\b(не\s+(требуется|нужн\w*|надо|обязательн\w*)|нет\s+необходимости|не\s+требует)",
                           re.IGNORECASE)


def handoff_summary(slots: dict, picks: dict, reason: str, model_summary: str = "",
                    last_client: str = "", seen: Seen | None = None) -> str:
    """Summary for the manager: need, slots, offered positions with totals, open question."""
    skip = {"proposed", "questions_asked", "chosen_offers", "need_categories", "outcome"}
    lines = [f"Причина: {reason}"]
    need = slots.get("need") or slots.get("line_id")
    lines.append(f"Потребность: {need or 'не названа'}")
    params = ", ".join(f"{k}={v}" for k, v in slots.items() if k not in skip and k != "need" and v not in (None, ""))
    lines.append(f"Параметры: {params or 'нет'}")
    if picks:
        pos = []
        for oid, p in list(picks.items())[-6:]:
            cov = f", покрывает {p['covers']}" if p.get("covers") else ""
            pos.append(f"{p.get('name') or oid} (id {oid}): {p.get('quantity')} × {p.get('unit_price')} = "
                       f"{p.get('total')} руб.{cov}")
        lines.append("Предложено: " + "; ".join(pos))
    elif seen is not None and seen.offer_ids:
        lines.append("Кандидаты: " + ", ".join(sorted(seen.offer_ids)[:8]))
    if last_client:
        lines.append(f"Открытый вопрос клиента: {last_client[:300]}")
    if model_summary:
        lines.append(f"Сводка агента: {model_summary[:500]}")
    return "\n".join(lines)


def _handoff(a: dict, ctx: ToolContext) -> tuple[dict, str]:
    reason = (a.get("reason") or "").strip() or "нужен менеджер"
    if NEG_REASON_RE.search(reason):
        raise ToolArgError("причина говорит, что менеджер не нужен: не передавай диалог, ответь клиенту сам")
    summary = handoff_summary({**ctx.dialog_slots, **{k: v for k, v in ctx.slot_updates.items() if v is not None}},
                              ctx.picks, reason, (a.get("summary") or "").strip(), ctx.client_text, ctx.seen)
    ctx.store.set_status(ctx.dialog_id, "handoff", reason=reason, summary=summary)
    ctx.handoff = {"reason": reason, "summary": summary}
    return {"status": "queued", "note": "Диалог в очереди менеджера. Скажи клиенту, что менеджер ответит здесь."}, reason


HANDLERS = {"catalog_search": _catalog_search, "lookup_list": _lookup_list, "line_variants": _line_variants,
            "pick_offer": _pick_offer, "price_offer": _price_offer, "need_variants": _need_variants,
            "find_analogs": _find_analogs, "kb_search": _kb_search, "kp_draft": _kp_draft, "handoff": _handoff}

# tools whose handler may block on SQLite or files; the catalog calls run in a thread.
_THREADED = {"catalog_search", "lookup_list", "line_variants", "pick_offer", "price_offer", "need_variants",
             "find_analogs", "kb_search"}


async def run_tool(name: str, args: dict, ctx: ToolContext) -> ToolResult:
    """Run one tool; errors become a JSON error for the model, never an exception."""
    t0 = time.monotonic()
    handler = HANDLERS.get(name)
    ctx.tools_used.append(name)
    try:
        if handler is None:
            raise ToolArgError(f"нет инструмента {name}; есть: {', '.join(TOOL_NAMES)}")
        if name in _THREADED:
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
