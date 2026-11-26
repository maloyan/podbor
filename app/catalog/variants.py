"""Variant matrix and exact offer choice inside one product line (or its family).

Price rule (names.bands, docs/PRICE_UNIT.md): the feed price is the price of ONE cart unit (шт.).
per_unit: one шт. = one seat; quantity = seats, total = price x quantity, covers = quantity.
per_pack: one шт. covers pack_size seats; the client's seats -> the smallest pack that covers
them (quantity 1); several packs only when no single pack is large enough and the shop allows more.
Totals are Decimal and computed here, never by the model.
"""
from __future__ import annotations

import math
import re
from decimal import Decimal
from typing import TYPE_CHECKING

from .models import Offer, PickResult, VariantMatrix
from .names import EDITION_SYNONYMS, SHOP_MAX_QTY, band_label, term_label

if TYPE_CHECKING:
    from .store import Catalog

ASK_ORDER = ["edition", "license_kind", "band", "term_months", "support_level", "support_months",
             "purpose", "arch", "org_type", "delivery"]
SLOT_ORDER = ["edition", "license_kind", "term_months", "support_level", "support_months", "purpose", "arch",
              "org_type", "delivery"]
DEFAULTS = {"license_kind": "new", "term_months": 12, "org_type": "commercial"}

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
_KIND_TEXT = {"new": "новая лицензия", "renewal": "продление", "upgrade": "обновление", "crossgrade": "переход (cross-grade)",
              "support": "техподдержка", "subscription": "подписка", "other": "другое"}
_ORG_TEXT = {"commercial": "для коммерческих организаций", "academic": "для образования", "government": "для госорганизаций",
             "nonprofit": "для НКО", "home": "для дома"}
_DIM_TEXT = {"edition": "редакция", "license_kind": "тип лицензии", "band": "количество", "term_months": "срок",
             "support_level": "уровень техподдержки", "support_months": "срок техподдержки", "purpose": "назначение",
             "arch": "архитектура", "org_type": "тип организации", "delivery": "поставка", "variant": "вариант"}


def _norm_slot(name: str, value):
    if value is None or value == "":
        return None
    if name == "license_kind":
        return _KIND_WORDS.get(str(value).strip().lower(), str(value).strip().lower())
    if name == "org_type":
        return _ORG_WORDS.get(str(value).strip().lower(), str(value).strip().lower())
    if name in ("term_months", "support_months"):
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
        return "physical" if v.startswith(("phys", "физ", "короб", "box", "диск")) else "electronic"
    return str(value).strip()


def _edition_match(o: Offer, v: str) -> bool:
    v = v.lower().replace("ё", "е")
    v = EDITION_SYNONYMS.get(v, v).lower()
    parts = [p.strip().lower().replace("ё", "е") for p in (o.edition or "").split(",") if p.strip()]
    if v in parts or any(p.startswith(v) or v.startswith(p) for p in parts if len(p) >= 4 and len(v) >= 4):
        return True
    return bool(re.search(r"(?<![\w])" + re.escape(v) + r"(?![\w])", o.name.lower().replace("ё", "е")))


def _value(o: Offer, dim: str):
    if dim == "band":
        return band_label(o.band_from, o.band_to, o.band_unit, o.price_unit)
    return getattr(o, dim)


def _match(o: Offer, dim: str, v) -> bool:
    if dim == "edition":
        return _edition_match(o, v)
    if dim in ("support_level", "purpose", "arch"):
        have = (getattr(o, dim) or "").lower()
        want = str(v).lower()
        return bool(have) and (have == want or have.startswith(want[:5]) or want in have)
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
    elif dim in ("term_months", "support_months"):
        vals.sort(key=lambda x: (x is None, x if isinstance(x, int) else 0))
    else:
        vals.sort(key=lambda x: (x is None, str(x)))
    return vals


def value_text(dim: str, v) -> str:
    """A dimension value in client words."""
    if v is None:
        return "не указано"
    if dim == "license_kind":
        return _KIND_TEXT.get(v, str(v))
    if dim == "org_type":
        return _ORG_TEXT.get(v, str(v))
    if dim in ("term_months", "support_months"):
        return term_label(v) or str(v)
    if dim == "delivery":
        return "электронная" if v == "electronic" else "физическая (коробка, диск)"
    return str(v)


def _apply_slots(offers: list[Offer], slots: dict):
    """Filter by the given slots. Return (offers, failed_slot, value, values_before_fail)."""
    rem = offers
    for dim in SLOT_ORDER:
        v = _norm_slot(dim, slots.get(dim))
        if v is None:
            continue
        nxt = [o for o in rem if _match(o, dim, v)]
        if dim in ("support_level", "purpose", "arch"):
            exact = [o for o in nxt if (getattr(o, dim) or "").lower() == str(v).lower()]
            nxt = exact or nxt  # «Сервер с 2 сокетами» must not also take «… + ВМ»
        if not nxt:
            return rem, dim, slots.get(dim), _distinct(rem, dim)
        rem = nxt
    return rem, None, None, None


# ---------- quantity ----------
def qty_bounds(o: Offer) -> tuple[int, int]:
    lo = o.qty_min or 1
    hi = o.qty_max if o.qty_max is not None else SHOP_MAX_QTY
    return lo, max(lo, hi)


def seats_per_unit(o: Offer) -> int | None:
    """Seats that one шт. covers: pack size, 1 for a seat licence, None for goods (hardware, unknown)."""
    if o.price_unit == "per_pack":
        return o.pack_size or o.band_to
    if o.product_type == "hardware":
        return None
    if o.qty_max is not None and o.qty_max > (o.qty_min or 1):
        return 1  # a quantity range wider than 1 is a per-seat band (docs/PRICE_UNIT.md)
    if o.band_unit in ("nodes", "users") or re.search(r"\bна 1 (?:пк|пользовател|устройств|узел|компьютер)|за 1 (?:пользовател|лиценз)|per user",
                                                       o.name, re.I):
        return 1
    return None


def fit(o: Offer, q: int) -> tuple[int, int | None] | None:
    """(quantity in шт., seats covered) that buys q seats (or q pieces) with this offer, or None."""
    lo, hi = qty_bounds(o)
    if o.price_unit == "per_pack":
        pack = seats_per_unit(o) or 1
        n = max(lo, math.ceil(q / pack))
        return (n, n * pack) if n <= hi else None
    if lo <= q <= hi:
        return q, (q if seats_per_unit(o) else None)
    return None


def _group_key(o: Offer) -> tuple:
    return tuple(getattr(o, d) for d in SLOT_ORDER)


def _by_quantity(offers: list[Offer], q: int):
    """Offers that buy q. Inside one slot group: a single pack beats several packs, then the least overshoot.
    Return (offers, {offer id: (qty, covers)}, note)."""
    fits = {o.id: fit(o, q) for o in offers}
    holding = [o for o in offers if fits[o.id]]
    note = ""
    if not holding:
        above = [o for o in offers if o.price_unit == "per_unit" and qty_bounds(o)[0] > q]
        if not above:
            return [], {}, ""
        lo = min(qty_bounds(o)[0] for o in above)
        holding = [o for o in above if qty_bounds(o)[0] == lo]
        fits = {o.id: (lo, lo if seats_per_unit(o) else None) for o in holding}
        note = f"Минимальная покупка для этой позиции: {lo} шт., поэтому количество поднято с {q} до {lo}."
        return holding, fits, note

    def cost(o):
        n, cov = fits[o.id]
        return (n > 1 and o.price_unit == "per_pack", (cov or q) - q)

    best: dict[tuple, tuple] = {}
    for o in holding:
        k = _group_key(o)
        if k not in best or cost(o) < best[k]:
            best[k] = cost(o)
    holding = [o for o in holding if cost(o) == best[_group_key(o)]]
    packs = sorted({fits[o.id][1] for o in holding if o.price_unit == "per_pack" and fits[o.id][1]})
    if packs and q not in packs:
        note = f"Пакета ровно на {q} нет, взят ближайший больший: на {packs[0]}."
    return holding, fits, note


def _open_dims(offers: list[Offer]) -> list[str]:
    return [d for d in ASK_ORDER if len(_distinct(offers, d)) > 1]


def _rank(o: Offer):
    return (o.price is not None, o.available, o.vendor_code is not None)


# ---------- result builders ----------
def explain_qty(o: Offer, qty: int, covers: int | None) -> str:
    """One Russian sentence about what the client buys."""
    if o.price_unit == "per_pack":
        pack = seats_per_unit(o)
        word = "узлов" if o.band_unit == "nodes" else "ПК/пользователей"
        if qty == 1:
            return f"Пакет на {pack} {word}, 1 шт. (цена за пакет)."
        return f"Пакет на {pack} {word}, {qty} шт., всего покрывает {covers}."
    lo, hi = qty_bounds(o)
    if o.qty_max is not None and hi > lo:
        what = {"nodes": "узел", "users": "пользователя"}.get(o.band_unit or "", "шт.")
        return f"Цена за {what} в диапазоне {lo}-{hi}, {qty} шт."
    if covers is None and (o.product_type == "hardware" or o.delivery == "physical"):
        return f"Цена за 1 шт., {qty} шт."
    if covers is None:
        return f"Цена за 1 шт., {qty} шт.; сколько мест покрывает 1 шт., в фиде не указано: проверьте у менеджера."
    return f"Цена за 1 лицензию (1 место), {qty} шт."


def priced(o: Offer, qty: int, covers: int | None, *, explain_head: str = "", note: str = "") -> PickResult:
    text = " ".join(p for p in (explain_head, explain_qty(o, qty, covers), note) if p).strip()
    if o.price is None:
        return PickResult(status="no_price", offer=o, line_id=o.line_id, quantity=qty, covers=covers,
                          price_unit=o.price_unit, explain=(text + " Цены в фиде нет: цена по запросу у менеджера.").strip())
    total = (o.price * Decimal(qty)).quantize(Decimal("0.01"))
    return PickResult(status="exact", offer=o, line_id=o.line_id, quantity=qty, covers=covers, unit_price=o.price,
                      total=total, price_unit=o.price_unit, explain=text)


def _default_qty(o: Offer) -> tuple[int, int | None]:
    lo, _ = qty_bounds(o)
    if o.price_unit == "per_pack":
        return lo, lo * (seats_per_unit(o) or 1)
    return lo, (lo if seats_per_unit(o) else None)


def _candidates(rem: list[Offer], fits: dict, dim: str | None, limit: int = 4) -> list[PickResult]:
    """Cheapest priced offer per value of the split dimension (then any), up to limit."""
    out, seen = [], set()
    ordered = sorted(rem, key=lambda o: (o.price is None, o.price or 0))
    for o in ordered:
        key = _value(o, dim) if dim else o.id
        if key in seen:
            continue
        seen.add(key)
        qty, cov = fits.get(o.id) or _default_qty(o)
        out.append(priced(o, qty, cov))
        if len(out) >= limit:
            break
    return out


def _ambiguous(rem: list[Offer], fits: dict, q_eff, note: str, open_slots: list[str]) -> PickResult:
    split = open_slots[0]
    vals = _distinct(rem, split)
    return PickResult(status="ambiguous", quantity=q_eff, open_slots=open_slots,
                      nearest={d: _distinct(rem, d) for d in open_slots},
                      split_slot=split, split_values=[value_text(split, v) for v in vals][:6],
                      candidates=_candidates(rem, fits, split),
                      explain=(f"Подходят {len(rem)} позиций. Уточните {_DIM_TEXT.get(split, split)}: "
                               f"{', '.join(value_text(split, v) for v in vals[:6])}. {note}").strip())


# ---------- public functions ----------
def _family_lines(cat: "Catalog", line_id: str) -> list[str]:
    line = cat.get_line(line_id)
    if not line or not line.family_id:
        return []
    return [r[0] for r in cat._con().execute(
        "SELECT line_id FROM lines WHERE family_id=? AND line_id<>? ORDER BY n_available DESC, n_priced DESC, n_offers DESC",
        (line.family_id, line_id))]


def line_variants(cat: "Catalog", line_id: str, family: bool = True, **slots) -> VariantMatrix:
    """Values that exist for the offers left after the slots. family=True: when a slot value is not in the
    line, the sibling lines of the same family are searched too (lines_used names them)."""
    line = cat.get_line(line_id)
    if line is None:
        raise KeyError(line_id)
    offers = cat._offers_of(line_id)
    rem, failed, fval, fvals = _apply_slots(offers, slots)
    used = [line_id]
    if failed and family:
        for sib in _family_lines(cat, line_id):
            r2, f2, _, _ = _apply_slots(cat._offers_of(sib), slots)
            if not f2:
                rem, failed, used = r2, None, [sib]
                break
    q = slots.get("quantity")
    if not failed and q:
        sel, _, _ = _by_quantity(rem, int(q))
        rem = sel or rem
    dims = {d: _distinct(rem, d) for d in ASK_ORDER}
    open_slots = _open_dims(rem) if not failed else []
    small = sorted(rem, key=_rank, reverse=True)[:12] if len(rem) <= 40 else []
    nearest = {failed: fvals} if failed else {}
    return VariantMatrix(line=line, dimensions=dims, open_slots=open_slots, offers=small,
                         n_offers=len(rem), n_priced=sum(1 for o in rem if o.price is not None),
                         status="no_match" if failed else "ok", nearest=nearest, lines_used=used,
                         explain=(f"Значения «{fval}» ({_DIM_TEXT.get(failed, failed)}) у «{line.title}» в фиде нет. "
                                  f"Есть: {', '.join(value_text(failed, v) for v in fvals)}.") if failed else "")


def _pick_in(cat: "Catalog", line, offers: list[Offer], quantity, slots) -> PickResult:
    rem, failed, fval, fvals = _apply_slots(offers, slots)
    if failed:
        shown = ", ".join(value_text(failed, v) for v in fvals if v is not None) or "в фиде не указано"
        return PickResult(status="no_match", nearest={failed: fvals}, line_id=line.line_id,
                          explain=f"Для «{line.title}» значения «{fval}» ({_DIM_TEXT.get(failed, failed)}) в фиде нет. Есть: {shown}.")
    q_eff, note, fits = None, "", {}
    if quantity is not None:
        sel, fits, note = _by_quantity(rem, int(quantity))
        if not sel:
            bands = _distinct(rem, "band")
            return PickResult(status="no_match", quantity=quantity, nearest={"band": bands}, line_id=line.line_id,
                              explain=f"Для {quantity} шт. подходящего диапазона нет. Есть: {', '.join(str(b) for b in bands)}.")
        rem = sel
        q_eff = fits[rem[0].id][0] if len({fits[o.id][0] for o in rem}) == 1 else None
    open_slots = _open_dims(rem)
    if open_slots == ["delivery"] and len({o.display_name for o in rem}) > len(_distinct(rem, "delivery")):
        open_slots = []  # different goods, not two deliveries of one good: ask the variant below
    if open_slots:
        return _ambiguous(rem, fits, q_eff, note, open_slots).model_copy(update={"line_id": line.line_id})
    ranked = sorted(rem, key=_rank, reverse=True)
    best = ranked[0]
    twins = {o.display_name for o in ranked if _rank(o) == _rank(best)}
    if len(twins) > 1:
        cands = _candidates([o for o in ranked if _rank(o) == _rank(best)], fits, None)
        q_eff = q_eff if q_eff is not None else (cands[0].quantity if cands else None)
        return PickResult(status="ambiguous", quantity=q_eff, open_slots=["variant"], line_id=line.line_id,
                          nearest={"variant": [f"{o.id}: {o.display_name}" for o in ranked[:12]]},
                          split_slot="variant", split_values=[o.display_name for o in ranked[:6]], candidates=cands,
                          explain=f"Под условия подходят {len(ranked)} позиций с разными названиями; выберите вариант.")
    qty, cov = fits.get(best.id) or _default_qty(best)
    head = [f"«{line.title}»"]
    for d in SLOT_ORDER:
        if slots.get(d) is not None:
            head.append(value_text(d, _value(best, d)))
    if best.term_months is not None and slots.get("term_months") is None:
        head.append(f"срок {term_label(best.term_months)}")
    return priced(best, qty, cov, explain_head=", ".join(head) + ".", note=note)


def pick_offer(cat: "Catalog", line_id: str, *, quantity: int | None = None, family: bool = True, **slots) -> PickResult:
    """Exact offer for the slots and the quantity (seats or pieces). family=True: when the line has no
    offer with these values, the sibling lines of the same family are tried; line_id of the result names
    the line that holds the offer."""
    line = cat.get_line(line_id)
    if line is None:
        hits = cat.search_lines(line_id.split("/")[-1].replace("-", " "), limit=5)
        return PickResult(status="no_match", explain=f"Линейки {line_id} нет в каталоге.",
                          nearest={"lines": [h.title for h in hits], "line_ids": [h.line_id for h in hits]})
    res = _pick_in(cat, line, cat._offers_of(line_id), quantity, slots)
    if res.status == "no_match" and family:
        for sib in _family_lines(cat, line_id):
            sl = cat.get_line(sib)
            r2 = _pick_in(cat, sl, cat._offers_of(sib), quantity, slots)
            if r2.status != "no_match":
                r2.explain = f"В линейке «{line.title}» такого варианта нет; он есть в «{sl.title}». {r2.explain}"
                return r2
    if res.status == "no_match" and "band" not in res.nearest:
        same_vendor = cat.search_lines(None, vendor=line.vendor, limit=12)
        res.nearest["lines"] = [h.title for h in same_vendor]
        res.nearest["line_ids"] = [h.line_id for h in same_vendor]
        res.explain += " Линейки производителя в фиде: " + "; ".join(res.nearest["lines"][:8]) + "."
    return res


def price_offer(cat: "Catalog", offer_id: str, quantity: int | None = None) -> PickResult:
    """Price ONE exact offer (article, URL or card) for a quantity. No widening to the line."""
    o = cat.get_offer(offer_id)
    if o is None:
        return PickResult(status="no_match", explain=f"Позиции {offer_id} нет в фиде.")
    if quantity is None:
        qty, cov = _default_qty(o)
        return priced(o, qty, cov)
    f = fit(o, int(quantity))
    if f:
        return priced(o, f[0], f[1])
    lo, hi = qty_bounds(o)
    pool = cat._offers_of(o.line_id)
    for sib in _family_lines(cat, o.line_id):
        pool += cat._offers_of(sib)
    def same_slots(x: Offer) -> bool:  # an unknown value (None) on either side does not block
        return all(a is None or b is None or a == b for a, b in zip(_group_key(o), _group_key(x)))

    near = [x for x in pool if x.id != o.id and same_slots(x) and fit(x, int(quantity))]
    near.sort(key=lambda x: (x.price is None, -int(x.available), (fit(x, int(quantity))[1] or 0)))
    unit = "Этот пакет покупают" if o.price_unit == "per_pack" else "Эту позицию покупают"
    return PickResult(status="quantity_out_of_band", offer=o, line_id=o.line_id, quantity=int(quantity),
                      price_unit=o.price_unit, unit_price=o.price,
                      nearest={"offer_ids": [x.id for x in near[:5]],
                               "offers": [f"{x.id}: {x.display_name} ({band_label(x.band_from, x.band_to, x.band_unit, x.price_unit) or 'любое количество'})"
                                          for x in near[:5]]},
                      candidates=[priced(x, *fit(x, int(quantity))) for x in near[:3]],
                      explain=(f"{unit} в количестве {lo}-{hi} шт."
                               + (f" (пакет на {seats_per_unit(o)})" if o.price_unit == "per_pack" else "")
                               + f": для {quantity} шт. не подходит."
                               + (f" Подходит: {near[0].display_name}." if near else " Подходящей позиции той же линейки нет.")))
