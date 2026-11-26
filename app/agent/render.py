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
        "name": g(d, "display_name", "name"),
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


def render_sources(seen: Seen, ids: list[str]) -> list[dict]:
    return [dict(seen.sources[s]) for s in ids if s in seen.sources]
