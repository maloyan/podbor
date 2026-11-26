"""Variant matrix and exact offer choice inside one product line.

Price rule (see names.bands): per_unit = price for one node, total = price x quantity;
per_pack = price for the whole pack («до N пользователей»), total = price x packs.
Totals are Decimal and computed here, never by the model.
"""
from __future__ import annotations

import re
from decimal import Decimal
from typing import TYPE_CHECKING

from .models import Offer, PickResult, VariantMatrix
from .names import band_label, term_label

if TYPE_CHECKING:
    from .store import Catalog

ASK_ORDER = ["edition", "license_kind", "band", "term_months", "org_type", "delivery"]
SLOT_ORDER = ["edition", "license_kind", "term_months", "org_type", "delivery"]

_KIND_WORDS = {
    "new": "new", "новая": "new", "новую": "new", "покупка": "new", "лицензия": "new", "base": "new",
    "renewal": "renewal", "продление": "renewal", "продлить": "renewal",
    "upgrade": "upgrade", "обновление": "upgrade", "crossgrade": "crossgrade", "cross-grade": "crossgrade",
    "переход": "crossgrade", "support": "support", "техподдержка": "support", "поддержка": "support",
    "subscription": "subscription", "подписка": "subscription", "other": "other",
}
_ORG_WORDS = {
    "commercial": "commercial", "коммерческая": "commercial", "коммерческий": "commercial", "юрлицо": "commercial",
    "academic": "academic", "академическая": "academic", "образование": "academic",
    "government": "government", "государственная": "government", "госучреждение": "government",
    "nonprofit": "nonprofit", "некоммерческая": "nonprofit", "нко": "nonprofit",
    "home": "home", "для дома": "home", "физлицо": "home",
}


def _norm_slot(name: str, value):
    if value is None or value == "":
        return None
    if name == "license_kind":
        return _KIND_WORDS.get(str(value).strip().lower(), str(value).strip().lower())
    if name == "org_type":
        return _ORG_WORDS.get(str(value).strip().lower(), str(value).strip().lower())
    if name == "term_months":
        if isinstance(value, int):
            return value
        v = str(value).strip().lower()
        if v.startswith("бессроч") or v == "perpetual":
            return 0
        m = re.match(r"(\d+)\s*(год|года|лет|y)", v)
        if m:
            return int(m.group(1)) * 12
        m = re.match(r"(\d+)", v)
        return int(m.group(1)) if m else v
    if name == "delivery":
        v = str(value).lower()
        return "physical" if v.startswith(("phys", "физ", "короб")) else "electronic"
    return str(value).strip()


def _edition_match(o: Offer, v: str) -> bool:
    v = v.lower()
    parts = [p.strip().lower() for p in (o.edition or "").split(",") if p.strip()]
    if v in parts or any(p.startswith(v) or v.startswith(p) for p in parts if len(p) >= 4 and len(v) >= 4):
        return True
    return bool(re.search(r"(?<![\w])" + re.escape(v) + r"(?![\w])", o.name.lower()))


def _value(o: Offer, dim: str):
    if dim == "band":
        return band_label(o.band_from, o.band_to, o.band_unit, o.price_unit)
    return getattr(o, dim)


def _match(o: Offer, dim: str, v) -> bool:
    if dim == "edition":
        return _edition_match(o, v)
    return getattr(o, dim) == v


def _distinct(offers: list[Offer], dim: str) -> list:
    vals = []
    for o in offers:
        x = _value(o, dim)
        if x not in vals:
            vals.append(x)
    if dim == "band":
        order = {band_label(o.band_from, o.band_to, o.band_unit, o.price_unit): (o.band_to or 0, o.band_from or 0) for o in offers}
        vals.sort(key=lambda x: order.get(x, (0, 0)))
    elif dim == "term_months":
        vals.sort(key=lambda x: (x is None, x if isinstance(x, int) else 0))
    else:
        vals.sort(key=lambda x: (x is None, str(x)))
    return vals


def _apply_slots(offers: list[Offer], slots: dict):
    """Filter by the given slots. Return (offers, failed_slot, value, values_before_fail)."""
    rem = offers
    for dim in SLOT_ORDER:
        v = _norm_slot(dim, slots.get(dim))
        if v is None:
            continue
        nxt = [o for o in rem if _match(o, dim, v)]
        if not nxt:
            return rem, dim, slots.get(dim), _distinct(rem, dim)
        rem = nxt
    return rem, None, None, None


def _holds(o: Offer, q: int) -> bool:
    if o.price_unit == "per_unit":
        return o.band_from is not None and o.band_from <= q <= (o.band_to or q)
    return o.band_to is None or o.band_to >= q


def _by_quantity(offers: list[Offer], q: int):
    """Offers for quantity q. Packs: the smallest pack that holds q. Return (offers, effective q, note)."""
    holding = [o for o in offers if _holds(o, q)]
    note = ""
    q_eff = q
    if not holding:
        above = [o for o in offers if o.price_unit == "per_unit" and o.band_from is not None and o.band_from > q]
        if above:
            lo = min(o.band_from for o in above)
            holding = [o for o in above if o.band_from == lo]
            q_eff = lo
            note = f"Минимальная покупка для этой позиции: {lo} шт., поэтому количество поднято с {q} до {lo}."
        else:
            return [], q, ""
    packs = [o for o in holding if o.price_unit == "per_pack" and o.band_to is not None]
    if packs:
        best: dict[tuple, int] = {}
        for o in packs:
            k = _group_key(o)
            best[k] = min(best.get(k, o.band_to), o.band_to)
        holding = [o for o in holding if o.price_unit == "per_unit" or o.band_to is None
                   or o.band_to == best[_group_key(o)]]
        sizes = sorted({o.band_to for o in holding if o.price_unit == "per_pack" and o.band_to})
        if sizes and q not in sizes:
            note = f"Пакета ровно на {q} нет, взят ближайший пакет больше: до {sizes[0]}."
    return holding, q_eff, note


def _group_key(o: Offer) -> tuple:
    return (o.edition, o.license_kind, o.term_months, o.org_type, o.delivery)


def _open_dims(offers: list[Offer], skip_band: bool = False) -> list[str]:
    out = []
    for d in ASK_ORDER:
        if d == "band" and skip_band:
            continue
        if len(_distinct(offers, d)) > 1:
            out.append(d)
    return out


def _rank(o: Offer):
    return (o.price is not None, o.available, o.vendor_code is not None)


def line_variants(cat: "Catalog", line_id: str, **slots) -> VariantMatrix:
    line = cat.get_line(line_id)
    if line is None:
        raise KeyError(line_id)
    offers = cat._offers_of(line_id)
    rem, failed, _, _ = _apply_slots(offers, slots)
    q = slots.get("quantity")
    if not failed and q:
        sel, _, _ = _by_quantity(rem, int(q))
        rem = sel or rem
    dims = {d: _distinct(rem, d) for d in ASK_ORDER}
    open_slots = _open_dims(rem)
    small = sorted(rem, key=_rank, reverse=True)[:12] if len(rem) <= 40 else []
    return VariantMatrix(line=line, dimensions=dims, open_slots=open_slots, offers=small,
                         n_offers=len(rem), n_priced=sum(1 for o in rem if o.price is not None))


def pick_offer(cat: "Catalog", line_id: str, *, quantity: int | None = None, **slots) -> PickResult:
    line = cat.get_line(line_id)
    if line is None:
        hits = cat.search_lines(line_id.split("/")[-1].replace("-", " "), limit=5)
        return PickResult(status="no_match", explain=f"Линейки {line_id} нет в каталоге.",
                          nearest={"lines": [h.title for h in hits], "line_ids": [h.line_id for h in hits]})
    offers = cat._offers_of(line_id)
    rem, failed, fval, fvals = _apply_slots(offers, slots)
    if failed:
        same_vendor = [h for h in cat.search_lines(None, vendor=line.vendor, limit=12)]
        nearest = {failed: fvals,
                   "lines": [h.title for h in same_vendor],
                   "line_ids": [h.line_id for h in same_vendor]}
        shown = ", ".join(str(v) for v in fvals if v is not None)
        if not shown:
            shown = f"у этой линейки {failed} в фиде не указан"
        others = "; ".join(nearest["lines"][:8])
        return PickResult(status="no_match", nearest=nearest,
                          explain=f"Для «{line.title}» значения «{fval}» ({failed}) в фиде нет. Есть: {shown}. "
                                  f"Линейки производителя в фиде: {others}.")
    q_eff = None
    note = ""
    if quantity is not None:
        sel, q_eff, note = _by_quantity(rem, int(quantity))
        if not sel:
            bands = _distinct(rem, "band")
            return PickResult(status="no_match", quantity=quantity, nearest={"band": bands},
                              explain=f"Для {quantity} шт. подходящего диапазона нет. Есть: {', '.join(str(b) for b in bands)}.")
        rem = sel
    open_slots = _open_dims(rem)
    if open_slots:
        return PickResult(status="ambiguous", quantity=q_eff, open_slots=open_slots,
                          nearest={d: _distinct(rem, d) for d in open_slots},
                          explain=f"Осталось {len(rem)} позиций, уточните: {', '.join(open_slots)}. {note}".strip())
    ranked = sorted(rem, key=_rank, reverse=True)
    best = ranked[0]
    twins = {o.display_name for o in ranked if _rank(o) == _rank(best)}
    if len(twins) > 1:
        return PickResult(status="ambiguous", quantity=q_eff, open_slots=["variant"],
                          nearest={"variant": [f"{o.id}: {o.display_name}" for o in ranked[:12]]},
                          explain=f"Под условия подходят {len(ranked)} позиций с разными названиями; выберите вариант.")
    parts = [f"Линейка «{line.title}»"]
    for d in SLOT_ORDER:
        if slots.get(d) is not None:
            parts.append(f"{d}={_value(best, d)}")
    band = _value(best, "band")
    if best.price_unit == "per_unit":
        qty = q_eff if q_eff is not None else (best.qty_min or best.band_from or 1)
        parts.append(f"диапазон {band}, цена за 1 шт. (per_unit)")
    else:
        if quantity is not None and best.band_to is not None:
            qty = 1
            parts.append(f"пакет {band} на {quantity} шт., цена за пакет (per_pack)")
        else:
            qty = quantity if quantity is not None else 1
            parts.append("цена за пакет (per_pack)" + (f", {band}" if band else ""))
    if best.term_months is not None:
        parts.append(f"срок {term_label(best.term_months)}")
    explain = "; ".join(parts) + ". " + note
    if best.price is None:
        return PickResult(status="no_price", offer=best, quantity=qty, explain=(explain + " Цена в фиде не указана: цена по запросу у менеджера.").strip())
    unit = best.price
    total = (unit * Decimal(qty)).quantize(Decimal("0.01"))
    return PickResult(status="exact", offer=best, quantity=qty, unit_price=unit, total=total, explain=explain.strip())
