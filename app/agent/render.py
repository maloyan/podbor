"""Server-side rendering of cards and sources. The model never writes a price.

Stock rule of the shop owner: every offer with a price is in stock («в наличии»); an offer with no price is
«цена по запросу · только через менеджера» and cannot be bought on the site now. The feed flag `available`
is not shown. With the 5 % coupon of the dialog the card also shows the price and the total after it.
"""
from __future__ import annotations

from decimal import Decimal
from typing import Any

from app.agent.checker import Seen
from app.agent.ports import as_dict
from app.agent.policy import COUPON_PERCENT, apply_coupon
from app.agent.tools import covers_text, g, registry_no, russian_label

UNIT_TEXT = {"per_unit": "за единицу", "per_pack": "за комплект"}
IN_STOCK = "в наличии"
NO_PRICE = "цена по запросу · только через менеджера"


def _money(x: Any) -> str | None:
    if x is None:
        return None
    v = Decimal(str(x))
    if v == 0:
        return None
    return str(v.quantize(Decimal(1))) if v == v.to_integral() else str(v.quantize(Decimal("0.01")))


def _fallback_pick(d: dict, quantity: Any) -> dict:
    """Quantity and total by code when the card offer was not picked: per-unit price and quantity in range."""
    try:
        q = int(quantity)
    except (TypeError, ValueError):
        return {}
    lo = g(d, "qty_min", "band_from")
    hi = g(d, "qty_max", "band_to")
    price = g(d, "price")
    if price is None or g(d, "price_unit") != "per_unit":
        return {}
    if (lo is not None and q < int(lo)) or (hi is not None and q > int(hi)):
        return {}
    return {"quantity": q, "total": _money(Decimal(str(price)) * q)}


def coupon_row(price: Any, quantity: Any) -> tuple[Decimal, Decimal]:
    """(unit price after the coupon, row total). The unit is rounded half-up to kopecks first, then the
    row total = rounded unit × quantity, so unit × quantity always equals the row total on paper."""
    unit = apply_coupon(Decimal(str(price)))
    return unit, unit * int(quantity)


def _line_of(catalog: Any, d: dict) -> dict:
    fn = getattr(catalog, "get_line", None)
    if not callable(fn) or not g(d, "line_id"):
        return {}
    try:
        return as_dict(fn(str(d["line_id"]))) or {}
    except Exception:  # noqa: BLE001  optional method
        return {}


def render_card(catalog: Any, offer_id: str, picks: dict, quantity: Any = None, coupon: str | None = None) -> dict | None:
    off = catalog.get_offer(str(offer_id))
    if off is None:
        return None
    d = as_dict(off)
    price = _money(g(d, "price"))
    pick = picks.get(str(offer_id)) or _fallback_pick(d, quantity)
    card = {
        "offer_id": str(offer_id),
        "name": _unesc(g(d, "display_name", "name")),
        "article": g(d, "article") or f"ID Store {offer_id}",
        "price": price,
        "price_text": f"{price} ₽" if price else "цена по запросу",
        "unit": UNIT_TEXT.get(g(d, "price_unit"), ""),
        "availability": IN_STOCK if price else NO_PRICE,
        "url": g(d, "url", "shop_url"),
        "can_buy": bool(price),
        "buy_url": g(d, "url", "shop_url") if price else None,
        "quantity": pick.get("quantity"),
        "total": pick.get("total") if price else None,
        "covers": pick.get("covers"),
        "covers_text": covers_text(d, pick),
    }
    if pick.get("covers") and g(d, "price_unit") == "per_pack":
        card["unit"] = f"за пакет на {pick['covers']}"
    if g(d, "buyer_note"):
        card["buyer_note"] = g(d, "buyer_note")
    # «российское ПО» mark: the catalog flag of the offer, else of its line; «реестр» only with a registry number
    rus = d if d.get("is_russian") is not None else _line_of(catalog, d)
    card["is_russian"] = bool(g(rus, "is_russian", default=False))
    if card["is_russian"]:
        card["russian_source"] = russian_label(rus)
        card["russian_url"] = g(rus, "russian_url")
        if registry_no(rus):
            card["registry_number"] = registry_no(rus)
    if not price:
        card["note"] = "на сайте сейчас не купить: цену даст менеджер"
    elif coupon:
        card["coupon_code"] = coupon
        card["coupon_percent"] = int(COUPON_PERCENT)
        card["price_after_coupon"] = _money(apply_coupon(Decimal(str(g(d, "price")))))
        if card["total"]:
            q, unit_price, total = card.get("quantity"), Decimal(str(g(d, "price"))), Decimal(str(card["total"]))
            try:
                qty = int(q) if q is not None else None
            except (TypeError, ValueError):
                qty = None
            if qty and qty > 0 and unit_price * qty == total:
                card["total_after_coupon"] = _money(coupon_row(unit_price, qty)[1])
            else:  # a pack price or a band total: no unit × quantity line on the card
                card["total_after_coupon"] = _money(apply_coupon(total))
    return card


def _unesc(x: Any) -> Any:
    """HTML entities of the feed («&quot;») never reach the client (wave 11, item 6)."""
    if not isinstance(x, str) or "&" not in x:
        return x
    import html  # noqa: PLC0415
    return html.unescape(x)


def render_sources(seen: Seen, ids: list[str]) -> list[dict]:
    out = []
    for s in ids:
        if s in seen.sources:
            d = dict(seen.sources[s])
            d["title"] = _unesc(d.get("title"))
            out.append(d)
    return out


# ---------------------------------------------------------------- side-by-side comparison of the variants

NO_DATA = "нет данных в карточке"
_KIND = {"new": "новая", "renewal": "продление", "upgrade": "обновление", "support": "техподдержка",
         "subscription": "подписка", "crossgrade": "cross-grade", "other": "другое"}
_ORG = {"commercial": "коммерческая", "academic": "академическая", "government": "государственная",
        "nonprofit": "некоммерческая", "home": "для дома"}


def _rub(x: Any) -> str:
    v = Decimal(str(x)).quantize(Decimal("0.01"))
    whole, frac = f"{v:.2f}".split(".")
    whole = f"{int(whole):,}".replace(",", " ")
    return f"{whole} ₽" if frac == "00" else f"{whole},{frac} ₽"


def _term(v: Any) -> str:
    try:
        n = int(v)
    except (TypeError, ValueError):
        return NO_DATA
    if n == 0:
        return "бессрочная"
    if n % 12 == 0:
        y = n // 12
        return f"{y} год" if y == 1 else (f"{y} года" if y < 5 else f"{y} лет")
    return f"{n} мес."


def _qty_cell(d: dict, pick: dict, client_qty: Any = None) -> str:
    """«пакет ровно на 50» / «пакет на 25, с запасом» / «50 шт., цена в диапазоне 50–99» / «3 шт.»."""
    cov, q, how = pick.get("covers"), pick.get("quantity"), pick.get("coverage")
    if g(d, "price_unit") == "per_pack" and cov:
        try:
            more = client_qty not in (None, "") and int(cov) > int(client_qty)
        except (TypeError, ValueError):
            more = False
        return f"пакет на {cov}, с запасом" if how == "reserve" or (how is None and more) else f"пакет ровно на {cov}"
    if q in (None, ""):
        return NO_DATA
    lo, hi = g(d, "band_from"), g(d, "band_to")
    if hi and g(d, "price_unit") == "per_unit" and lo != hi:
        return f"{q} шт., цена в диапазоне {lo or 1}–{hi}"
    return f"{q} шт."


def _one(catalog: Any, card: dict, pick: dict, cover: list | None, missing: list | None,
         client_qty: Any = None) -> dict:
    """Cells of one offer: catalog facts only, NO_DATA when the card has no such fact."""
    d = as_dict(catalog.get_offer(str(card["offer_id"]))) or {}
    unit = g(d, "unit_label")
    kind = _KIND.get(str(g(d, "license_kind")), None) if g(d, "license_kind") else None
    org = _ORG.get(str(g(d, "org_type")), None) if g(d, "org_type") else None
    plats = [str(p) for p in (g(d, "platforms", default=[]) or [])]
    if card.get("is_russian"):
        rus = f"да, в реестре № {card['registry_number']}" if card.get("registry_number") else "да"
    elif "is_russian" in card:
        rus = "нет"
    else:
        rus = NO_DATA
    price = g(d, "price")
    unit_txt = card.get("unit") or ""
    return {
        "covers": ", ".join(cover) if cover else NO_DATA,
        "unit": unit if unit and unit != "в фиде не указано" else NO_DATA,
        "term": _term(g(d, "term_months")),
        "kind": ", ".join(x for x in (kind, org) if x) or NO_DATA,
        "qty": _qty_cell(d, pick, client_qty),
        "unit_price": (_rub(price) + (f" {unit_txt}" if unit_txt else "")) if price not in (None, "", 0) else NO_DATA,
        "total": _rub(pick["total"]) if pick.get("total") not in (None, "") else NO_DATA,
        "platform": ", ".join(plats) if plats else NO_DATA,
        "russian": rus,
        "delivery": g(d, "delivery_text") or ({"electronic": "электронная", "physical": "физическая"}.get(
            str(g(d, "delivery")), NO_DATA)),
        "missing": (", ".join(missing) if missing else "—") if missing is not None else NO_DATA,
        "why": card.get("why") or NO_DATA,
        "_total": Decimal(str(pick["total"])) if pick.get("total") not in (None, "") else None,
        "_n_cover": len(cover or []),
    }


ROWS = [("covers", "Что закрывает"), ("unit", "Единица лицензии"), ("term", "Срок"), ("kind", "Тип лицензии"),
        ("qty", "Количество"), ("unit_price", "Цена за единицу"), ("total", "Итого"), ("platform", "Платформа"),
        ("russian", "Российский вендор"), ("delivery", "Поставка"), ("missing", "Чего нет в комплекте"),
        ("why", "Почему подходит")]


def render_compare(catalog: Any, cards: list[dict], picks: dict, cover: dict | None = None,
                   missing: dict | None = None, bundles: list | None = None, quantity: Any = None) -> dict | None:
    """ONE compare block for 2 or 3 variants of a selection, by code from catalog facts only. A bundle (2 items of
    one variant) shows both items and the summed total. None when there are not 2-3 variants."""
    cover, missing = cover or {}, missing or {}
    ids = [c["offer_id"] for c in cards if c and c.get("offer_id")]
    groups: list[list[str]] = []
    used: set[str] = set()
    for b in bundles or []:
        bids = [str(x) for x in (b.get("ids") or [])]
        if len(bids) >= 2 and all(x in ids for x in bids) and not used & set(bids):
            groups.append(bids)
            used |= set(bids)
    for oid in ids:
        if oid not in used:
            groups.append([oid])
    groups.sort(key=lambda grp: ids.index(grp[0]))
    if not 2 <= len(groups) <= 3:
        return None
    by_id = {c["offer_id"]: c for c in cards}
    variants, cols = [], []
    for i, grp in enumerate(groups, 1):
        parts = [_one(catalog, by_id[o], picks.get(o) or {}, cover.get(o),
                      missing.get(o) if o in missing else ([] if o in cover else None), quantity) for o in grp]
        if len(parts) == 1:
            col = parts[0]
        else:  # a bundle: each cell names both items; the total is the sum of the two rows
            col = {k: " + ".join(dict.fromkeys(str(p[k]) for p in parts)) for k, _ in ROWS}
            tot = [p["_total"] for p in parts]
            col["_total"] = sum(tot, Decimal(0)) if all(t is not None for t in tot) else None
            col["total"] = _rub(col["_total"]) if col["_total"] is not None else NO_DATA
            covs = list(dict.fromkeys(w for o in grp for w in (cover.get(o) or [])))
            col["covers"] = ", ".join(covs) + " (вместе)" if covs else col["covers"]
            col["_n_cover"] = len(covs)
        cols.append(col)
        variants.append({"label": f"Вариант {i}", "offer_ids": grp,
                         "name": " + ".join(str(by_id[o].get("name") or o) for o in grp),
                         "url": by_id[grp[0]].get("url")})
    q = quantity or next((picks.get(o, {}).get("quantity") for o in ids if picks.get(o, {}).get("quantity")), None)
    rows = [{"key": k, "label": (f"Итого на {q}" if k == "total" and q else label), "cells": [c[k] for c in cols]}
            for k, label in ROWS]
    marks = []
    totals = [c["_total"] for c in cols]
    if all(t is not None for t in totals) and min(totals) < max(totals):
        marks.append({"variant": totals.index(min(totals)), "text": "дешевле"})
    nc = [c["_n_cover"] for c in cols]
    if max(nc) > 0 and nc.count(max(nc)) == 1:
        marks.append({"variant": nc.index(max(nc)), "text": "закрывает больше"})
    return {"kind": "compare", "variants": variants, "rows": rows, "marks": marks}
