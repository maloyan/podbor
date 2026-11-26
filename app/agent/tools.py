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
        "description": "Проверить список позиций клиента: артикулы (можно с *), id предложений, ссылки на магазин, названия.",
        "parameters": {"type": "object", "properties": {
            "items": {"type": "array", "items": {"type": "string"}, "maxItems": 20}}, "required": ["items"]}}},
    {"type": "function", "function": {
        "name": "line_variants",
        "description": "Какие редакции, типы лицензии, сроки, типы организации и диапазоны есть у линейки "
                       "после учёта известных параметров; open_slots = что ещё нужно спросить.",
        "parameters": {"type": "object", "properties": {
            "line_id": _str_schema("line_id из catalog_search"), "slots": SLOTS_SCHEMA}, "required": ["line_id"]}}},
    {"type": "function", "function": {
        "name": "pick_offer",
        "description": "Выбрать точное предложение линейки для количества и параметров. Код считает цену за единицу "
                       "и сумму. status: exact | ambiguous | no_match (см. nearest) | no_price.",
        "parameters": {"type": "object", "properties": {
            "line_id": _str_schema("line_id"), "quantity": {"type": "integer", "minimum": 1},
            "slots": SLOTS_SCHEMA}, "required": ["line_id"]}}},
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
                       "offer_id только из pick_offer со статусом exact.",
        "parameters": {"type": "object", "properties": {
            "items": {"type": "array", "items": {"type": "object", "properties": {
                "offer_id": {"type": "string"}, "quantity": {"type": "integer", "minimum": 1}},
                "required": ["offer_id", "quantity"]}},
            "client": _str_schema("название организации клиента, если он его дал")}, "required": ["items"]}}},
    {"type": "function", "function": {
        "name": "handoff",
        "description": "Передать диалог менеджеру: особые условия, скидки, нет цены, нет в каталоге, вопрос вне базы знаний.",
        "parameters": {"type": "object", "properties": {
            "reason": _str_schema("короткая причина"),
            "summary": _str_schema("сводка для менеджера: что хочет клиент, что уже подобрано")},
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
           "available": g(d, "available"), "source_id": f"offer:{oid}"}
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
    if not lines:
        data["hint"] = "Ничего не найдено. Расширь запрос (категория, вендор) или задай клиенту уточняющий вопрос."
    return data, f"{len(lines)} линеек" + (f", потребность: {data['need_hits'][0]['need']}" if data.get("need_hits") else "")


def _lookup_list(a: dict, ctx: ToolContext) -> tuple[dict, str]:
    items = [str(x) for x in (a.get("items") or []) if str(x).strip()][:20]
    if not items:
        raise ToolArgError("items: нужен непустой список позиций")
    res = []
    for raw in ctx.catalog.lookup(items):
        d = as_dict(raw)
        item = {"code": g(d, "code", "query"), "status": g(d, "status", default="not_found")}
        if g(d, "kind"):
            item["kind"] = d["kind"]
        if g(d, "offers"):
            item["offers"] = [_offer(o, ctx) for o in d["offers"][:4]]
            if (g(d, "n_matched") or 0) > 4:
                item["n_matched"] = d["n_matched"]
        if g(d, "lines"):
            item["lines"] = [_line(x, ctx) for x in d["lines"][:3]]
        if g(d, "offer") is not None:
            item["offer"] = _offer(d["offer"], ctx)
        elif g(d, "offer_id"):
            off = ctx.catalog.get_offer(str(d["offer_id"]))
            if off is not None:
                item["offer"] = _offer(off, ctx)
        if g(d, "line") is not None:
            item["line"] = _line(d["line"], ctx)
        elif g(d, "line_id"):
            ctx.seen.add_line(str(d["line_id"]), g(d, "display_name", "title"))
            item["line_id"] = str(d["line_id"])
            item["title"] = g(d, "display_name", "title")
        res.append(item)
    found = sum(1 for r in res if r["status"] != "not_found")
    return {"items": res[:MAX_OFFERS]}, f"найдено {found} из {len(res)}"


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
    slots = _clean_slots(a.get("slots"))
    vm = as_dict(ctx.catalog.line_variants(str(lid), **slots))
    offers = [_offer(o, ctx) for o in (g(vm, "offers", default=[]) or [])][:MAX_OFFERS]
    dims = g(vm, "dimensions", default={}) or {}
    for vals in dims.values():
        for v in vals or []:
            ctx.seen.add_words(str(v))
            ctx.seen.add_number(v) if isinstance(v, int) else None
    data = {"line": _line(g(vm, "line"), ctx) if g(vm, "line") else {"line_id": lid},
            "dimensions": dims, "open_slots": g(vm, "open_slots", default=[]), "offers": offers,
            "n_offers": g(vm, "n_offers"), "n_priced": g(vm, "n_priced")}
    if g(vm, "nearest"):
        data["nearest"] = vm["nearest"]
        _register_nearest(vm["nearest"], ctx)
    ctx.slot_updates.update({"line_id": str(lid), **slots})
    return data, f"{data['n_offers']} предложений, открыто: {', '.join(map(str, data['open_slots'])) or 'нет'}"


def _pick_offer(a: dict, ctx: ToolContext) -> tuple[dict, str]:
    lid = _resolve_line(a.get("line_id"), ctx)
    qty = a.get("quantity")
    try:
        qty = int(qty) if qty is not None else None
    except (TypeError, ValueError):
        raise ToolArgError("quantity: целое число")
    slots = _clean_slots(a.get("slots"))
    pr = as_dict(ctx.catalog.pick_offer(str(lid), quantity=qty, **slots))
    status = g(pr, "status", default="no_match")
    offer = _offer(g(pr, "offer"), ctx)
    data = {"status": status, "offer": offer, "quantity": g(pr, "quantity", default=qty),
            "unit_price": _num(g(pr, "unit_price")), "total": _num(g(pr, "total")),
            "explain": g(pr, "explain"), "open_slots": g(pr, "open_slots", default=[]),
            "nearest": g(pr, "nearest", default={})}
    _register_nearest(data["nearest"], ctx)
    ctx.seen.add_number(data["quantity"])
    if status == "no_price":
        data["hint"] = "Цены нет в каталоге (цена по запросу). Предложи клиенту передать запрос менеджеру."
    elif status == "no_match":
        data["hint"] = "Такого значения нет. Назови клиенту варианты из nearest, ничего не придумывай."
    elif status == "ambiguous":
        data["hint"] = "Несколько вариантов: задай клиенту вопрос по первому из open_slots."
    if offer and status == "exact":
        ctx.picks[offer["offer_id"]] = {"quantity": data["quantity"], "unit_price": _dec_str(g(pr, "unit_price")),
                                        "total": _dec_str(g(pr, "total")), "explain": data["explain"]}
    ctx.slot_updates.update({"line_id": str(lid), "quantity": qty, **slots})
    return {k: v for k, v in data.items() if v not in (None, [], {})}, \
        f"{status}" + (f": {offer['name']}" if offer else "")


def _find_analogs(a: dict, ctx: ToolContext) -> tuple[dict, str]:
    lid = _resolve_line(a.get("line_id"), ctx)
    hits = ctx.catalog.analogs(str(lid), russian_only=bool(a.get("russian_only")), limit=5)
    lines = [_line(h, ctx) for h in hits][:MAX_LINES]
    data: dict = {"lines": lines}
    if not lines:
        data["hint"] = "Аналогов в каталоге нет. Скажи это прямо или предложи менеджера."
    return data, f"{len(lines)} аналогов" + (" (российские)" if a.get("russian_only") else "")


def _kb_search(a: dict, ctx: ToolContext) -> tuple[dict, str]:
    q = (a.get("query") or "").strip()
    if not q:
        raise ToolArgError("query обязателен")
    entries = []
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
        return {"entries": entries, "hint": "По этой теме решает менеджер: ответь по записи и предложи handoff."}, \
            f"{len(entries)} записей, нужен менеджер"
    if not entries:
        kb_log = getattr(ctx.kb, "log_unanswered", None)
        if callable(kb_log):
            kb_log(ctx.dialog_id, q)
        else:
            ctx.store.log_unanswered(ctx.dialog_id, q)
        return {"entries": [], "hint": "В базе знаний ответа нет. Не отвечай от себя: предложи менеджера."}, "0 записей"
    return {"entries": entries}, f"{len(entries)} записей"


def _kp_draft(a: dict, ctx: ToolContext) -> tuple[dict, str]:
    if not CONSENT_RE.search(ctx.client_text or ""):
        raise ToolArgError("клиент ещё не согласился на КП: сначала спроси его согласие")
    items = a.get("items") or []
    if not items:
        raise ToolArgError("items: нужен список {offer_id, quantity}")
    rows = []
    for it in items[:20]:
        oid = str(it.get("offer_id"))
        if oid not in ctx.seen.offer_ids:
            raise ToolArgError(f"offer_id {oid} не приходил из pick_offer")
        off = ctx.catalog.get_offer(oid)
        if off is None:
            raise ToolArgError(f"offer_id {oid} нет в каталоге")
        d = as_dict(off)
        price = g(d, "price")
        if price is None or Decimal(str(price)) == 0:
            raise ToolArgError(f"у {oid} нет цены: КП не собрать, передай менеджеру")
        qty = int(it.get("quantity") or ctx.picks.get(oid, {}).get("quantity") or 1)
        article = g(d, "article") or f"ID Store {oid}"
        rows.append({"offer_id": oid, "article": article, "name": g(d, "display_name", "name"),
                     "quantity": qty, "price": Decimal(str(price))})
    valid = dt.date.today() + dt.timedelta(days=5)
    path = ctx.kp_builder(rows, a.get("client") or None, "100% предоплата", "уточнит менеджер", valid)
    kp_id = ctx.store.add_kp(ctx.dialog_id, str(path), rows)
    ctx.kp_url = f"/kp/{kp_id}.pdf"
    return {"status": "draft", "positions": len(rows),
            "note": "Черновик КП передан менеджеру на проверку. Ссылку покажет виджет."}, f"КП {kp_id}, {len(rows)} поз."


def _handoff(a: dict, ctx: ToolContext) -> tuple[dict, str]:
    reason = (a.get("reason") or "").strip() or "нужен менеджер"
    summary = (a.get("summary") or "").strip()
    ctx.store.set_status(ctx.dialog_id, "handoff", reason=reason, summary=summary)
    ctx.handoff = {"reason": reason, "summary": summary}
    return {"status": "queued", "note": "Диалог в очереди менеджера. Скажи клиенту, что менеджер ответит здесь."}, reason


HANDLERS = {"catalog_search": _catalog_search, "lookup_list": _lookup_list, "line_variants": _line_variants,
            "pick_offer": _pick_offer, "find_analogs": _find_analogs, "kb_search": _kb_search,
            "kp_draft": _kp_draft, "handoff": _handoff}

# tools whose handler may block on SQLite or files; the catalog calls run in a thread.
_THREADED = {"catalog_search", "lookup_list", "line_variants", "pick_offer", "find_analogs", "kb_search"}


async def run_tool(name: str, args: dict, ctx: ToolContext) -> ToolResult:
    """Run one tool; errors become a JSON error for the model, never an exception."""
    t0 = time.monotonic()
    handler = HANDLERS.get(name)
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
