"""Server-side rendering of cards and sources. The model never writes a price."""
from __future__ import annotations

from decimal import Decimal
from typing import Any

from app.agent.checker import Seen
from app.agent.ports import as_dict
from app.agent.tools import covers_text, g

UNIT_TEXT = {"per_unit": "за единицу", "per_pack": "за комплект"}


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


def render_card(catalog: Any, offer_id: str, picks: dict, quantity: Any = None) -> dict | None:
    off = catalog.get_offer(str(offer_id))
    if off is None:
        return None
    d = as_dict(off)
    price = _money(g(d, "price"))
    pick = picks.get(str(offer_id)) or _fallback_pick(d, quantity)
    available = g(d, "available")
    card = {
        "offer_id": str(offer_id),
        "name": g(d, "display_name", "name"),
        "article": g(d, "article") or f"ID Store {offer_id}",
        "price": price,
        "price_text": f"{price} ₽" if price else "цена по запросу",
        "unit": UNIT_TEXT.get(g(d, "price_unit"), ""),
        "availability": ("доступно к заказу" if available else "под заказ, срок уточнит менеджер"),
        "url": g(d, "url", "shop_url"),
        "quantity": pick.get("quantity"),
        "total": pick.get("total") if price else None,
        "covers": pick.get("covers"),
        "covers_text": covers_text(d, pick),
    }
    if pick.get("covers") and g(d, "price_unit") == "per_pack":
        card["unit"] = f"за пакет на {pick['covers']}"
    if g(d, "buyer_note"):
        card["buyer_note"] = g(d, "buyer_note")
    if not price:
        card["note"] = "цену и срок уточнит менеджер"
    return card


def render_sources(seen: Seen, ids: list[str]) -> list[dict]:
    return [dict(seen.sources[s]) for s in ids if s in seen.sources]
