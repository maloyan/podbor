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
    "legalization": "legalization", "легализация": "legalization", "ggk": "legalization",
}
_ORG_WORDS = {
    "commercial": "commercial", "коммерческая": "commercial", "коммерческий": "commercial", "юрлицо": "commercial",
    "academic": "academic", "академическая": "academic", "образование": "academic",
    "government": "government", "государственная": "government", "госучреждение": "government",
    "nonprofit": "nonprofit", "некоммерческая": "nonprofit", "нко": "nonprofit",
    "home": "home", "для дома": "home", "физлицо": "home",
}
_KIND_TEXT = {"new": "новая лицензия", "renewal": "продление", "upgrade": "обновление", "crossgrade": "переход (cross-grade)",
              "support": "техподдержка", "subscription": "подписка", "other": "другое",
              "legalization": "легализация (GGK)"}
_ORG_TEXT = {"commercial": "для коммерческих организаций", "academic": "для образования", "government": "для госорганизаций",
             "nonprofit": "для НКО", "home": "для дома"}
_DIM_TEXT = {"edition": "редакция", "license_kind": "тип лицензии", "band": "количество", "term_months": "срок",
             "support_level": "уровень техподдержки", "support_months": "срок техподдержки", "purpose": "назначение",
             "arch": "архитектура", "org_type": "тип организации", "delivery": "поставка", "variant": "вариант",
             "client_type": "тип клиента"}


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


# Edition words in the other language or short form, both ways: Kaspersky «Select» = «Стандартный»,
# «Advanced» = «Расширенный», «Pro» = «Professional», «Плюс» = «Plus».
EDITION_ALIASES: dict[str, list[str]] = {
    "select": ["стандартный"], "стандартный": ["select"], "стандарт": ["стандартный"],
    "advanced": ["расширенный"], "расширенный": ["advanced"],
    "total": ["total"], "тотал": ["total"],
    "pro": ["professional"], "про": ["professional"], "профессиональный": ["professional"],
    "professional": ["профессиональный"], "плюс": ["plus"], "plus": ["плюс"],
}


def edition_forms(v: str) -> list[str]:
    """Lowercase forms of a client's edition word: itself, its synonym (Astra) and its aliases (Select)."""
    v = str(v).strip().lower().replace("ё", "е")
    out = [v, EDITION_SYNONYMS.get(v, v).lower(), *EDITION_ALIASES.get(v, [])]
    return list(dict.fromkeys(x for x in out if x))


def _edition_match(o: Offer, v: str) -> bool:
    parts = [p.strip().lower().replace("ё", "е") for p in (o.edition or "").split(",") if p.strip()]
    name = o.name.lower().replace("ё", "е")
    for f in edition_forms(v):
        if f in parts or any(p.startswith(f) or f.startswith(p) for p in parts if len(p) >= 4 and len(f) >= 4):
            return True
        if re.search(r"(?<![\w])" + re.escape(f) + r"(?![\w])", name):
            return True
        # wave 14 (R05, batch 2 F): a phrase of unit or deployment words («физический сервер», «виртуальная машина»,
        # «рабочая станция») names the offer in another case form («для физического сервера»): every word by its stem
        words = f.split()
        if len(words) >= 2 and all(len(w) >= 4 for w in words) and all(
                re.search(r"(?<![\w])" + re.escape(w[:max(4, len(w) - 3)]), name) for w in words):
            return True
    return False


def _value(o: Offer, dim: str):
    if dim == "band":
        return band_label(o.band_from, o.band_to, o.band_unit, o.price_unit)
    return getattr(o, dim)


def _match(o: Offer, dim: str, v) -> bool:
    if dim == "edition":
        return _edition_match(o, v)
    if dim == "org_type" and v == "commercial":
        # The feed names the organisation type only for some offers (Dr.Web «Комплексная защита»: 1 of 46 packs says
        # «коммерческая»). An offer with no type is the ordinary commercial licence, not a different product.
        return o.org_type in (None, "commercial")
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


NONE_OPTION_VALUES = {"", "не указано", "не определено", "unknown", "другое или отсутствует", "none", "null"}


def none_value(v) -> bool:
    """True for a value that says nothing (None, «не указано», «не определено», «unknown», empty)."""
    return v is None or str(v).strip().lower() in NONE_OPTION_VALUES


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


def client_type(value) -> str | None:
    """The client's type in the feed's words of the param «Пользователь»: Физлицо | Юрлицо | НКО."""
    v = str(value or "").strip().lower()
    if not v:
        return None
    if re.search(r"физ|частн|самозанят|дом", v):
        return "Физлицо"
    if re.search(r"нко|некоммерч", v):
        return "НКО"
    if re.search(r"юр|ооо|\bао\b|\bип\b|компан|организац", v):
        return "Юрлицо"
    return None


def _apply_slots(offers: list[Offer], slots: dict):
    """Filter by the given slots. Return (offers, failed_slot, value, values_before_fail).
    client_type («физлицо», «самозанятый», «юрлицо»): offers whose «Пользователь» param names other client types only
    are dropped; offers that do not state it stay."""
    rem = offers
    ct = client_type(slots.get("client_type"))
    if ct:
        keep = [o for o in rem if not o.client_types or ct in o.client_types]
        if not keep:
            return rem, "client_type", slots.get("client_type"), sorted({t for o in rem for t in o.client_types})
        rem = keep
    for dim in SLOT_ORDER:
        v = _norm_slot(dim, slots.get(dim))
        if v is None:
            continue
        nxt = [o for o in rem if _match(o, dim, v)]
        if dim in ("support_level", "purpose", "arch", "edition"):
            want = edition_forms(v) if dim == "edition" else [str(v).lower().replace("ё", "е")]
            exact = [o for o in nxt if (getattr(o, dim) or "").lower().replace("ё", "е") in want]
            nxt = exact or nxt  # «Сервер с 2 сокетами» must not also take «… + ВМ»; «Расширенный» not «… Плюс»
        if not nxt:
            return rem, dim, slots.get(dim), _distinct(rem, dim)
        rem = nxt
    return rem, None, None, None


# ---------- quantity ----------
def qty_bounds(o: Offer) -> tuple[int, int]:
    lo = o.qty_min or 1
    hi = o.qty_max if o.qty_max is not None else SHOP_MAX_QTY
    if o.qty_max is None and lo >= SHOP_MAX_QTY:
        hi = 10 * lo  # «от 20001 шт.» (Solar webProxy): an open tier above the page's usual 9999 limit
    return lo, max(lo, hi)


def seats_per_unit(o: Offer) -> int | None:
    """Seats that one шт. covers: pack size, 1 for a seat licence, None for goods (hardware, unknown)."""
    if o.price_unit == "per_pack":
        return o.pack_size or o.band_to
    if o.product_type == "hardware":
        return None
    if o.qty_max is not None and o.qty_max > (o.qty_min or 1):
        return 1  # a quantity range wider than 1 is a per-seat band (docs/PRICE_UNIT.md)
    if o.qty_max is None and (o.qty_min or 1) > 1 and o.band_unit in ("users", "nodes"):
        return 1  # an open top tier «от 2500 шт.» of a seat ladder
    if o.band_unit in ("nodes", "users") or re.search(r"\bна 1 (?:пк|пользовател|устройств|узел|компьютер|учетн\w* запис)|за 1 (?:пользовател|лиценз|учетн)|per user|"
                                                       r"для (?:одной )?рабочей станции|на 1 (?:рабочую станцию|арм)|на (?:одном|одно|1) рабоч\w* мест",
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
    out = []
    for d in ASK_ORDER:
        vals = _distinct(offers, d)
        if d == "org_type":
            vals = list(dict.fromkeys("commercial" if v is None else v for v in vals))  # unknown = commercial
        if len(vals) > 1:
            out.append(d)
    return out


def coverage(o: Offer | None, want: int | None, covers: int | None) -> str | None:
    """How a priced offer covers the client's seats: exact (a pack of exactly that size), reserve (a bigger pack),
    band (a per-seat band or tier that holds the quantity), None (goods, no quantity, or unknown seats)."""
    if o is None or not want or covers is None:
        return None
    if o.price_unit == "per_pack":
        return "exact" if covers == want else ("reserve" if covers > want else None)
    lo, hi = qty_bounds(o)
    if o.qty_max is not None and hi > lo or (o.qty_max is None and lo > 1):
        return "band"
    return "exact" if covers == want else None


def coverage_text(res: PickResult, want: int | None) -> str:
    """One sentence for the client about pack coverage (empty for bands and goods)."""
    if res.coverage == "exact" and res.price_unit == "per_pack":
        return f"Пакет ровно на {want}: точное совпадение."
    if res.coverage == "reserve":
        return f"Пакет на {res.covers} покрывает {want} с запасом (+{res.covers - want})."
    return ""


def with_coverage(res: PickResult, want: int | None) -> PickResult:
    """Set res.coverage (and of its candidates) and add the coverage sentence to explain once."""
    if not want:
        return res
    for r in [res, *res.candidates]:
        if r.offer is not None and r.status in ("exact", "no_price"):
            r.coverage = coverage(r.offer, int(want), r.covers)
            t = coverage_text(r, int(want))
            if t and t not in r.explain:
                r.explain = f"{r.explain} {t}".strip()
    return res


def _rank(o: Offer):
    # price presence = in stock (the shop owner, 2026-11-26); the feed's available flag does not rank. An add-on of the
    # base licence («Additional Managed Devices (bundle of 100)») ranks below the base editions (wave 9).
    return (o.price is not None, not ADDON.search(o.name or ""), o.vendor_code is not None)


# ---------- default purchase (new licence, commercial organisation) ----------
NOT_DEFAULT_KINDS = {"renewal", "upgrade", "crossgrade", "support", "legalization"}
# Kinds a NEW buyer can buy: a full licence, a subscription, or an unlabelled key («Windows 11 Pro FQC-10572, ключ»).
NEW_KINDS = {"new", "subscription", "other"}
NEW_ORGS_EXCLUDED = {"academic", "government", "nonprofit"}


def is_new_offer(o: Offer) -> bool:
    """A priced or unpriced offer that a new commercial buyer can buy: not renewal, upgrade, cross-grade, support or
    legalization, not academic, government or NGO only."""
    return o.license_kind in NEW_KINDS and o.org_type not in NEW_ORGS_EXCLUDED
NOT_DEFAULT_ORGS = {"academic", "government", "nonprofit", "home"}
# Add-ons to a base licence (extra disk, top-up to the end of a term, add-on modules): never the default answer.
ADDON = re.compile(r"дополнительн\w* (?:дисков\w*|пространств\w*|модул\w*|пакет\w*|лиценз\w*|устройств\w*|подключ\w*)|"
                   r"дозакуп|\badd-?on\b|общий диск|\badditional\b", re.I)


def soft_defaults(offers: list[Offer], slots: dict) -> tuple[list[Offer], dict[str, str]]:
    """A client who names no licence kind buys a full new licence; one who names no organisation type is a
    company. Drop renewal, upgrade, cross-grade and support-only offers, and academic, government, NGO and home
    offers, while other offers remain. Return (offers, {slot: value applied})."""
    applied: dict[str, str] = {}
    keep = [o for o in offers if not ADDON.search(o.name)]
    if keep and len(keep) < len(offers):
        offers, applied["addon"] = keep, "no"
    if _norm_slot("license_kind", slots.get("license_kind")) is None:
        keep = [o for o in offers if o.license_kind not in NOT_DEFAULT_KINDS]
        if keep and len(keep) < len(offers):
            offers, applied["license_kind"] = keep, "new"
    if _norm_slot("org_type", slots.get("org_type")) is None:
        keep = [o for o in offers if o.org_type not in NOT_DEFAULT_ORGS]
        if keep and len(keep) < len(offers):
            offers, applied["org_type"] = keep, "commercial"
    return offers, applied


def _defaults_note(applied: dict[str, str], before: list[Offer]) -> str:
    if not set(applied) - {"addon"}:
        return ""
    parts = []
    if "license_kind" in applied:
        other = sorted({_KIND_TEXT.get(o.license_kind, o.license_kind) for o in before if o.license_kind in NOT_DEFAULT_KINDS})
        parts.append("новая лицензия" + (f" (есть также: {', '.join(other)})" if other else ""))
    if "org_type" in applied:
        other = sorted({_ORG_TEXT.get(o.org_type, o.org_type) for o in before if o.org_type in NOT_DEFAULT_ORGS})
        parts.append("для коммерческой организации" + (f" (есть также: {', '.join(other)})" if other else ""))
    return "По умолчанию: " + "; ".join(parts) + "."


# ---------- product family ----------
_TITLE_EDITION = re.compile(r"^(?:стандартн\w*|расширенн\w*|профессиональн\w*|корпоративн\w*|базов\w*|standard|"
                            r"professional|enterprise|basic|premium|ultimate|плюс|plus)$", re.I)
_TITLE_ORG = re.compile(r"^(?:академическ\w*|коммерческ\w*|государствен\w*|некоммерческ\w*|russian|edition)$")
_PREP = {"для", "на", "с", "со", "в", "и", "for", "and"}


def title_core(title: str, vendor: str) -> tuple[str, str]:
    """(product core, edition words) of a line title. Lines of one family with the same core are one product
    («MDaemon» = «MDaemon Messaging Server»; KES Стандартный = KES Расширенный, other edition). A different
    target after «для» is a different product («… для почтовых серверов» is not «… для интернет-шлюзов»)."""
    from .ingest import _FAMILY_DROP
    from .names import vendor_brand
    from .search import cyr2lat, lat2cyr, tokens

    brand = {t for t in tokens(vendor_brand(vendor)) if len(t) >= 3}
    brand |= {cyr2lat(t) for t in brand} | {lat2cyr(t) for t in brand}
    core, ed = [], []
    for t in tokens(title.replace("ALSE", "Astra Linux Special Edition")):
        if t in brand or t in _FAMILY_DROP or t in _PREP or _TITLE_ORG.match(t):
            continue
        (ed if _TITLE_EDITION.match(t) else core).append(t)
    return " ".join(core), " ".join(ed)


def _title_edition_text(title: str) -> str | None:
    words = [w for w in re.split(r"\s+", title) if _TITLE_EDITION.match(w.lower().strip("«»\"(),"))]
    return " ".join(words) or None


def product_siblings(cat: "Catalog", line_id: str, slots: dict | None = None) -> list[str]:
    """Family lines that sell the SAME product as line_id: same title core; and the same edition word when the
    line's title names one, unless the client asked for an edition (then every edition of the product)."""
    line = cat.get_line(line_id)
    if not line:
        return []
    core, ed = title_core(line.title, line.vendor)
    want_ed = _norm_slot("edition", (slots or {}).get("edition")) is not None
    out = []
    for sib in _family_lines(cat, line_id):
        sl = cat.get_line(sib)
        c2, e2 = title_core(sl.title, sl.vendor)
        if c2 != core:
            continue
        if e2 != ed and not want_ed:
            continue  # «KES Cloud» stays the base edition unless the client names Plus or Professional
        out.append(sib)
    if want_ed:  # «… Cloud» + «Plus» = the line «… Cloud Plus» (another family id, same product)
        for sib in edition_lines(cat, line):
            if sib not in out and sib != line_id:
                out.append(sib)
    return out


def edition_lines(cat: "Catalog", line) -> list[str]:
    """Lines of the vendor whose title is this line's title + edition words only («Kaspersky Endpoint Security
    Cloud» -> «… Cloud Plus», «… Cloud Professional»)."""
    rows = cat._con().execute("SELECT line_id, title FROM lines WHERE vendor=? AND title LIKE ? AND line_id<>?",
                              (line.vendor, line.title.replace("%", "") + " %", line.line_id)).fetchall()
    out = []
    for lid, title in rows:
        tail = title[len(line.title):].split()
        if tail and all(_TITLE_EDITION.match(w.lower().strip("«»\"(),")) for w in tail):
            out.append(lid)
    return out


def resolve_edition(cat: "Catalog", line, value):
    """The client's edition words relative to the line: words of the line title are dropped («Cloud Plus» on
    «Kaspersky Endpoint Security Cloud» -> «Plus»). None when only title words remain: the client named the line's
    own (base) edition."""
    from .search import tokens

    if value is None or str(value).strip() == "":
        return value
    own = set(tokens(line.title)) | set(tokens(line.vendor))
    words = [w for w in str(value).split() if not (set(tokens(w)) and set(tokens(w)) <= own)]
    if not words:
        return None
    return " ".join(words)


def pool_offers(cat: "Catalog", line_ids: list[str]) -> list[Offer]:
    """Offers of several lines of one product. An offer with no edition takes the edition word of its line title,
    so the edition dimension tells the lines apart."""
    if len(line_ids) == 1:
        return cat._offers_of(line_ids[0])
    out: list[Offer] = []
    for lid in line_ids:
        ln = cat.get_line(lid)
        ed = _title_edition_text(ln.title) if ln else None
        for o in cat._offers_of(lid):
            out.append(o.model_copy(update={"edition": ed}) if ed and not o.edition else o)
    return out


# ---------- quantity fit of a whole line ----------
def raised(fits: dict, offers: list[Offer], q: int | None) -> bool:
    """True when _by_quantity could serve q only by raising it to a minimum purchase."""
    return bool(q) and bool(offers) and all(fits.get(o.id) and fits[o.id][0] > q and o.price_unit == "per_unit"
                                            for o in offers)


def new_offers(offers: list[Offer], license_kind: str | None = None) -> list[Offer]:
    """Offers a new buyer can buy (NEW_KINDS), or the offers of the licence kind the caller names. Unlike
    soft_defaults this does NOT fall back to renewals when a line has nothing else: such a line has no new offer."""
    if license_kind:
        k = _norm_slot("license_kind", license_kind)
        return [o for o in offers if o.license_kind == k]
    return [o for o in offers if o.license_kind in NEW_KINDS]


def quantity_fit(cat: "Catalog", line_id: str, q: int, license_kind: str | None = None) -> tuple[bool, PickResult | None, bool]:
    """(a priced default offer of the line buys q seats with no minimum raise, the exact default pick or None,
    the fitting offers are seat licences: not per server or storage, not media kits or goods).
    Default pick = new licence, 12 months, commercial, each applied while offers still match. Only new licences
    and subscriptions count unless license_kind is given (a renewal is never the price for a new buyer)."""
    line = cat.get_line(line_id)
    if line is None:
        return False, None, False
    offers, _ = soft_defaults(new_offers(cat._offers_of(line_id), license_kind), {"license_kind": license_kind})
    fitting = [o for o in offers if o.price is not None and fit(o, q)]
    if not fitting:
        return False, None, False
    seat = not SERVER_BASIS.search(line.title) and any(
        seats_per_unit(o) is not None and not SERVER_BASIS.search(o.name) for o in fitting)
    s: dict = {}
    for k, v in DEFAULTS.items():
        if k == "org_type":
            continue  # soft_defaults keeps commercial AND unknown organisation types
        nv = _norm_slot(k, v)
        if any(_match(o, k, nv) for o in fitting):
            s[k] = v
    if license_kind:
        s["license_kind"] = license_kind
    r = _pick_in(cat, line, offers, q, s)
    return True, _cheapest(r), seat  # an ambiguous default pick: its cheapest exact candidate


# Licence basis in names: per server, processor, core, installation or storage unit (not per seat).
SERVER_BASIS = re.compile(r"количеств\w* (?:серверов|процессоров|ядер|сокетов|инсталляций|хостов|виртуальных машин)|"
                          r"на \d+ (?:сервер|процессор|ядр|сокет|хост|инсталляц)|за (?:сервер|процессор|ядро|сокет)|"
                          r"per (?:server|cpu|core|socket|processor|host|installation)|систем\w* хранени|"
                          r"\b\d+ ?(?:тб|tb)\b|инсталляц|для серверов|server security|\bсервер(?:а|ов)? (?:с|на) \d", re.I)


def _cheapest(r: PickResult) -> PickResult | None:
    if r.status == "exact":
        return r
    ok = [c for c in r.candidates if c.status == "exact" and c.total is not None]
    return min(ok, key=lambda c: c.total) if ok else None


def fitting_lines(cat: "Catalog", vendor: str, q: int, *, exclude: str | None = None,
                  category_id: int | None = None, limit: int = 5) -> list[tuple[str, str, PickResult | None]]:
    """Lines of the vendor whose priced offers buy q seats with no minimum raise: (line_id, title, pick), where
    pick = the exact default pick, else the cheapest priced candidate. Rank by fit: seat licences before licences
    per server or storage, same category first, the least overshoot of q, then the lowest total."""
    rows = cat._con().execute(
        "SELECT line_id, title, category_id, n_priced FROM lines WHERE vendor=? AND n_priced>0 AND line_id<>? "
        "ORDER BY n_priced DESC, n_offers DESC LIMIT 80", (vendor, exclude or "")).fetchall()
    found = []
    for lid, title, cid, npr in rows:
        line = cat.get_line(lid)
        offers, _ = soft_defaults(new_offers(cat._offers_of(lid)), {})
        fitting = [o for o in offers if o.price is not None and fit(o, q)]
        if not fitting:
            continue
        r = _pick_in(cat, line, offers, q, {k: v for k, v in DEFAULTS.items() if k != "org_type"
                                            and any(_match(o, k, _norm_slot(k, v)) for o in fitting)})
        pick = _cheapest(r)
        server = bool(SERVER_BASIS.search(title)) or all(SERVER_BASIS.search(o.name) for o in fitting)
        over = min((fit(o, q)[1] or q) - q for o in fitting)
        noseat = all(seats_per_unit(o) is None for o in fitting)  # media kits, goods: not a licence for q seats
        found.append(((server or noseat, cid != category_id, over, pick is None, pick.total if pick else 0, -npr),
                      lid, title, pick))
    found.sort(key=lambda x: x[0])
    return [(lid, title, pick) for _, lid, title, pick in found[:limit]]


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
    if (o.qty_max is not None and hi > lo) or (o.qty_max is None and lo > 1 and seats_per_unit(o)):
        whom = {"nodes": "узлов", "users": "пользователей"}.get(o.band_unit or "", "шт.")
        what = {"nodes": "узел", "users": "пользователя"}.get(o.band_unit or "", "шт.")
        rng = f"{lo}-{hi}" if o.qty_max is not None else f"от {lo}"
        return f"Диапазон {rng} {whom}, цена за {what}, {qty} шт."
    if covers is None and (o.product_type == "hardware" or o.delivery == "physical"):
        return f"Цена за 1 шт., {qty} шт."
    if covers is None:
        return f"Цена за 1 шт., {qty} шт.; сколько мест покрывает 1 шт., в фиде не указано: проверьте у менеджера."
    return f"Цена за 1 лицензию (1 место), {qty} шт."


def priced(o: Offer, qty: int, covers: int | None, *, explain_head: str = "", note: str = "") -> PickResult:
    term = ("Срок действия в фиде не указан: уточните у менеджера."
            if o.term_months is None and o.product_type == "software" and o.license_kind in ("new", "subscription") else "")
    text = " ".join(p for p in (explain_head, explain_qty(o, qty, covers), term, note) if p).strip()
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
    # wave 11 (record 100782): «не указано», «не определено», «unknown» and empty values are never a choice option
    vals = [v for v in _distinct(rem, split) if not none_value(v)]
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
        "SELECT line_id FROM lines WHERE family_id=? AND line_id<>? ORDER BY n_priced DESC, n_offers DESC",
        (line.family_id, line_id))]


def line_variants(cat: "Catalog", line_id: str, family: bool = True, **slots) -> VariantMatrix:
    """Values that exist for the offers left after the slots. family=True: when a slot value is not in the
    line, the sibling lines of the same family are searched too (lines_used names them)."""
    line = cat.get_line(line_id)
    if line is None:
        raise KeyError(line_id)
    if "edition" in slots:
        slots = {**slots, "edition": resolve_edition(cat, line, slots["edition"])}
    sibs = product_siblings(cat, line_id, slots) if family else []
    offers = pool_offers(cat, [line_id, *sibs])
    rem, failed, fval, fvals = _apply_slots(offers, slots)
    used = list(dict.fromkeys(o.line_id for o in rem)) or [line_id]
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
    before = rem
    rem, applied = soft_defaults(rem, slots)
    dnote = _defaults_note(applied, before)
    if _norm_slot("license_kind", slots.get("license_kind")) is None and rem and all(
            o.license_kind in NOT_DEFAULT_KINDS for o in rem):
        kinds = sorted({_KIND_TEXT.get(o.license_kind, o.license_kind) for o in rem})
        dnote = (f"Новых лицензий в «{line.title}» нет, только: {', '.join(kinds)}. " + dnote).strip()
    if _norm_slot("org_type", slots.get("org_type")) is None and rem and all(
            o.org_type in NOT_DEFAULT_ORGS - {"home"} for o in rem):  # «для дома» is a noisy feed label
        orgs = sorted({_ORG_TEXT.get(o.org_type, o.org_type) for o in rem})
        dnote = (f"Позиции «{line.title}» только {', '.join(orgs)}. " + dnote).strip()
    res = _pick_rest(cat, line, rem, quantity, slots)
    res.defaults_applied = applied
    if dnote:
        res.explain = f"{res.explain} {dnote}".strip()
    return res


def _pick_rest(cat: "Catalog", line, rem: list[Offer], quantity, slots) -> PickResult:
    q_eff, note, fits = None, "", {}
    up = False
    if quantity is not None:
        sel, fits, note = _by_quantity(rem, int(quantity))
        top = max((qty_bounds(o)[1] * (seats_per_unit(o) or 1) if o.price_unit == "per_pack" else qty_bounds(o)[1]
                   for o in rem), default=None)
        if not sel and top is not None and int(quantity) > top:
            bands = _distinct(rem, "band")
            return PickResult(status="quantity_out_of_band", quantity=int(quantity), line_id=line.line_id,
                              nearest={"band": bands, "max_quantity": [top]},
                              explain=(f"«{line.title}»: самый большой диапазон в фиде до {top} шт., а нужно {quantity}. "
                                       "Объём выше самого большого диапазона рассчитывает менеджер (цена по запросу)."))
        if not sel:
            bands = _distinct(rem, "band")
            return PickResult(status="no_match", quantity=quantity, nearest={"band": bands}, line_id=line.line_id,
                              explain=f"Для {quantity} шт. подходящего диапазона нет. Есть: {', '.join(str(b) for b in bands)}.")
        up = raised(fits, sel, int(quantity))
        bands = _distinct(rem, "band")
        rem = sel
        q_eff = fits[rem[0].id][0] if len({fits[o.id][0] for o in rem}) == 1 else None
    if up:
        # The line sells from a minimum above the quantity: price the minimum as a candidate, do not sell it as
        # the answer. pick_offer adds the vendor's lines that fit the quantity to nearest.
        inner = _pick_choice(cat, line, rem, fits, q_eff, note, slots)
        cands = [inner] if inner.status in ("exact", "no_price") else inner.candidates
        lo = min(qty_bounds(o)[0] for o in rem)
        return PickResult(status="quantity_out_of_band", quantity=int(quantity), line_id=line.line_id,
                          nearest={"band": bands, "min_quantity": [lo]}, candidates=cands[:4],
                          explain=(f"«{line.title}» продаётся от {lo} шт.: на {quantity} шт. позиции нет, "
                                   f"минимальная покупка {lo} шт. показана как вариант."))
    return _pick_choice(cat, line, rem, fits, q_eff, note, slots)


def _pick_choice(cat: "Catalog", line, rem: list[Offer], fits: dict, q_eff, note: str, slots) -> PickResult:
    open_slots = _open_dims(rem)
    if open_slots == ["delivery"] and len({o.display_name for o in rem}) > len(_distinct(rem, "delivery")):
        open_slots = []  # different goods, not two deliveries of one good: ask the variant below
    if open_slots:
        return _ambiguous(rem, fits, q_eff, note, open_slots).model_copy(update={"line_id": line.line_id})
    ranked = sorted(rem, key=_rank, reverse=True)
    best = ranked[0]
    twins = {o.display_name for o in ranked if _rank(o) == _rank(best)}
    if len(twins) > 1 and not slots.get("edition"):
        # «… + Сертификат ФСТЭК» next to the plain licence with the same slots: the plain licence is the default
        plain = [o for o in ranked if not _CERT_ADDON.search(o.name)]
        if plain and len(plain) < len(ranked):
            ranked = plain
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


_CERT_ADDON = re.compile(r"\+\s*сертификат\w* фстэк", re.I)


def platform_filter(offers: list[Offer], platform: list[str] | None) -> tuple[list[Offer], int]:
    """Offers for the client's platform words: drop offers whose platforms are known and none is hinted; keep those
    that name a hinted platform, else those with no platform data. Return (offers, best fit: 2 named, 1 unknown, 0 none)."""
    from .names import platform_fit, platform_hint

    want = platform_hint(platform)
    if not want:
        return offers, 1
    scored = [(platform_fit(o.platforms, want), o) for o in offers]
    top = max((f for f, _ in scored), default=0)
    return ([o for f, o in scored if f == top] if top else []), top


def pick_offer(cat: "Catalog", line_id: str, *, quantity: int | None = None, family: bool = True,
               platform: list[str] | None = None, **slots) -> PickResult:
    """Exact offer for the slots and the quantity (seats or pieces). family=True: when the line has no
    offer with these values, the sibling lines of the same family are tried; line_id of the result names
    the line that holds the offer."""
    line = cat.get_line(line_id)
    if line is None:
        hits = cat.search_lines(line_id.split("/")[-1].replace("-", " "), limit=5)
        return PickResult(status="no_match", explain=f"Линейки {line_id} нет в каталоге.",
                          nearest={"lines": [h.title for h in hits], "line_ids": [h.line_id for h in hits]})
    if "edition" in slots:
        slots = {**slots, "edition": resolve_edition(cat, line, slots["edition"])}
    sibs = product_siblings(cat, line_id, slots) if family else []
    pool = pool_offers(cat, [line_id, *sibs])
    pool, pfit = platform_filter(pool, platform)
    if not pool:
        have = sorted({p for o in pool_offers(cat, [line_id, *sibs]) for p in o.platforms})
        return PickResult(status="no_match", line_id=line_id, nearest={"platforms": have},
                          explain=(f"«{line.title}» в фиде только для платформ: {', '.join(have)}; "
                                   f"для {', '.join(platform or [])} позиций нет."))
    res = _pick_in(cat, line, pool, quantity, slots)
    if platform and pfit == 1 and res.status != "no_match":
        res.explain = f"{res.explain} Платформа в фиде не указана: уточните, что продукт подходит для {', '.join(platform)}.".strip()
    if res.offer is not None and res.offer.line_id != line_id:
        sl = cat.get_line(res.offer.line_id)
        res.line_id = res.offer.line_id
        res.explain = f"Позиция из линейки «{sl.title}» того же продукта. {res.explain}"
    above = "max_quantity" in res.nearest  # a volume above the largest band: a manager prices it, no other product
    if quantity and not above and (res.status == "quantity_out_of_band" or (res.status == "no_match" and "band" in res.nearest)):
        lines = fitting_lines(cat, line.vendor, int(quantity), exclude=line_id, category_id=line.category_id)
        lines = [x for x in lines if x[0] not in sibs]
        if lines:
            res.nearest["lines"] = [t for _, t, _ in lines]
            res.nearest["line_ids"] = [lid for lid, _, _ in lines]
            alt = [p for _, _, p in lines if p is not None][:3]
            res.candidates = (alt + res.candidates)[:4]
            res.explain += (f" На {quantity} шт. у производителя подходят: "
                            + "; ".join(f"{t}" + (f" ({p.total} руб.)" if p else "") for _, t, p in lines[:3]) + ".")
    if res.status == "no_match" and "band" not in res.nearest:
        same_vendor = cat.search_lines(None, vendor=line.vendor, limit=12)
        res.nearest["lines"] = [h.title for h in same_vendor]
        res.nearest["line_ids"] = [h.line_id for h in same_vendor]
        res.explain += " Линейки производителя в фиде: " + "; ".join(res.nearest["lines"][:8]) + "."
    return with_coverage(res, quantity)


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
        return with_coverage(priced(o, f[0], f[1]), quantity)
    lo, hi = qty_bounds(o)
    pool = cat._offers_of(o.line_id)
    for sib in _family_lines(cat, o.line_id):
        pool += cat._offers_of(sib)
    def same_slots(x: Offer) -> bool:  # an unknown value (None) on either side does not block
        return all(a is None or b is None or a == b for a, b in zip(_group_key(o), _group_key(x)))

    near = [x for x in pool if x.id != o.id and same_slots(x) and fit(x, int(quantity))]
    near.sort(key=lambda x: (x.price is None, (fit(x, int(quantity))[1] or 0)))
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
