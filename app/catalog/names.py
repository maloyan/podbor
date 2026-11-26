"""Parse offer names and params into structured fields.

Every function here is pure: it takes strings and returns values.
The rules follow the real feed of 2026-11-25 (see docs/SPEC.md section 2).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

NONE_VALUES = {"другое или отсутствует", "не определено", ""}

# Phrases that start the licence part of a name. The product stem ends before them.
_KIND_START = re.compile(
    r"(?:^|\s)(?:"
    r"базов\w* лиценз\w*|лиценз\w*|продлени\w*|cross-?grade|перекрестн\w*|"
    r"подписк\w*|обновлени\w*|техподдержк\w*|техническ\w* поддержк\w*|"
    r"сертификат\w*|бессрочн\w*|subscription|license|renewal|upgrade|"
    r"на \d+ (?:год|года|лет|мес)|\d+ (?:пк|пользовател\w*|узл\w*)|"
    r"количеств\w*|по кол-ву|версия на|для академическ\w*|для образовательн\w*|"
    r"для коммерческ\w*|для государствен\w*"
    r")(?=\s|$|[,.;)])",
    re.I,
)
_QUOTED = re.compile(r"[«\"]([^»\"]{3,80})[»\"]")
_SPACES = re.compile(r"\s+")


def clean_name(name: str) -> str:
    """Name without the trailing comma of cut names and extra spaces."""
    return _SPACES.sub(" ", name).strip().rstrip(",").strip()


def is_cut(name: str) -> bool:
    """True when the feed cut the name (it ends with a comma)."""
    return name.rstrip().endswith(",")


def strip_vendor(name: str, vendor: str) -> str:
    """Remove the vendor prefix that the feed puts before most names."""
    n = name.strip()
    v = vendor.strip()
    if v and n.lower().startswith(v.lower() + " "):
        return n[len(v):].strip()
    return n


def product_stem(name: str, vendor: str) -> str:
    """Product part of a name: before the first bracket, comma or licence phrase."""
    n = strip_vendor(clean_name(name), vendor)
    cut = len(n)
    for ch in ("(", ","):
        i = n.find(ch)
        if 0 <= i < cut:
            cut = i
    m = _KIND_START.search(n)
    if m and m.start() < cut:
        cut = m.start()
    stem = n[:cut].strip(" .-–:;")
    if len(stem) < 3:
        q = _QUOTED.search(n)
        if q:
            stem = q.group(1).strip()
        else:
            words = n.split()
            while words and _FILLER.match(words[0]):
                words.pop(0)
            rest = " ".join(words)
            stem = re.split(r"[(,]| для | на базе ", rest)[0].strip(" .-")[:80]
    stem = stem.strip("«»\" ")
    if stem.count("«") > stem.count("»"):
        stem += "»"
    elif stem.count("»") > stem.count("«"):
        stem = stem.replace("»", "")
    return stem


_LEGAL = re.compile(r"\b(?:ltd|inc|llc|gmbh|corp|corporation|co|pvt|ооо|ао|пао|зао|программы и лицензии)\b\.?", re.I)


def vendor_brand(vendor: str) -> str:
    """Vendor name without quotes and legal forms: «АО «Р7»» -> Р7."""
    v = re.sub(r"[«»\"]", "", vendor)
    v = _LEGAL.sub(" ", v)
    return re.sub(r"[\s,.]+", " ", v).strip()


def line_title(stem: str, vendor: str) -> str:
    """Stem with the vendor brand in front when the stem does not name the vendor."""
    from .search import cyr2lat, lat2cyr, tokens

    brand = vendor_brand(vendor)
    forms = lambda text: {f(t)[:3] for t in tokens(text) if len(t) >= 3 for f in (cyr2lat, lat2cyr)}  # noqa: E731
    vt, st = forms(brand), forms(stem)
    if not vt or vt & st:
        return stem
    return f"{brand} {stem}"


_FILLER = re.compile(
    r"^(?:сертификат\w*|техподдержк\w*|техническ\w*|поддержк\w*|на|ос|по|лицензи\w*|обновлени\w*|"
    r"продлени\w*|и|с|включенн\w*|консультаци\w*|использовани\w*|право\w*)$",
    re.I,
)


def norm_key(text: str) -> str:
    """Lowercase key for grouping: no quotes, no punctuation runs."""
    t = text.lower().replace("ё", "е")
    t = re.sub(r"[«»\"'’]", "", t)
    t = re.sub(r"[^\w.+#-]+", " ", t)
    return _SPACES.sub(" ", t).strip()


# ---------- licence kind ----------
_RX_CROSS = re.compile(r"cross-?grade|перекрестн", re.I)
_RX_SUPPORT = re.compile(r"техподдерж|техническ\w* поддерж|сопровождени|support|поддержк", re.I)
_RX_RENEW = re.compile(r"продлени|renewal|extension", re.I)
_RX_UPGRADE = re.compile(r"(?<!на )обновлени|upgrade|переход с", re.I)
_RX_SUB = re.compile(r"подписк|subscription", re.I)
_RX_SUB_NEW = re.compile(r"лицензи\w* с подпиской", re.I)
_RX_NEW = re.compile(r"лиценз|базов|полная версия|\bbase\b|license|коробк|бессрочн", re.I)

_PARAM_KIND = {
    "полная версия": "new", "базовая": "new", "лицензия": "new",
    "подписка": "subscription", "продление": "renewal", "обновление": "upgrade",
    "техподдержка": "support", "перекрестное обновление": "crossgrade",
}


def license_kind(name: str, params: dict[str, list[str]]) -> str:
    """Licence kind from the name first, then from the param «Тип лицензии»."""
    n = name
    if _RX_CROSS.search(n):
        return "crossgrade"
    if _RX_RENEW.search(n) and not re.search(r"продлени\w* (?:технической поддержки|техподдержки|сертификата)", n, re.I):
        return "renewal"
    if _RX_SUPPORT.search(n):
        return "support"
    if _RX_UPGRADE.search(n):
        return "upgrade"
    if _RX_SUB.search(n) and not _RX_SUB_NEW.search(n):
        return "subscription"
    for v in params.get("Тип лицензии", []):
        k = _PARAM_KIND.get(v.strip().lower())
        if k:
            return k
    if _RX_NEW.search(n) or _RX_SUB_NEW.search(n):
        return "new"
    return "other"


# ---------- term ----------
_RX_TERM_Y = re.compile(r"на (\d+)[- ]?(?:х )?(?:год|года|лет)\b", re.I)
_RX_TERM_M = re.compile(r"(\d+)\s*(?:мес|месяц)", re.I)
_RX_PERP = re.compile(r"бессрочн|perpetual", re.I)


def term_months(name: str, params: dict[str, list[str]]) -> int | None:
    """Term in months; 0 = бессрочная; None = unknown."""
    m = _RX_TERM_Y.search(name)
    if m:
        return int(m.group(1)) * 12
    m = _RX_TERM_M.search(name)
    if m and int(m.group(1)) <= 120:
        return int(m.group(1))
    if _RX_PERP.search(name):
        return 0
    for v in params.get("Срок действия", []):
        v = v.strip().lower()
        if v.startswith("бессроч"):
            return 0
        m = re.match(r"(\d+)\s*мес", v)
        if m:
            return int(m.group(1))
        m = re.match(r"(\d+)\s*(?:год|года|лет)", v)
        if m:
            return int(m.group(1)) * 12
    return None


# ---------- organisation type ----------
_ORG_NAME = [
    ("academic", re.compile(r"академическ|образовательн|учебн|education|academic|\bedu\b|студент", re.I)),
    ("government", re.compile(r"государствен|government|\bgov\b", re.I)),
    ("nonprofit", re.compile(r"некоммерческ|non-?profit|\bнко\b", re.I)),
    ("home", re.compile(r"для дома|домашн|\bhome\b", re.I)),
    ("commercial", re.compile(r"коммерческ|commercial|корпоративн\w* заказчик|юридическ", re.I)),
]
_ORG_PARAM = {
    "коммерческая": "commercial", "академическая": "academic",
    "государственная": "government", "некоммерческая": "nonprofit", "для дома": "home",
}


def org_type(name: str, params: dict[str, list[str]]) -> str | None:
    """Organisation type from the name, then from «Тип организации»."""
    for key, rx in _ORG_NAME:
        if rx.search(name):
            return key
    vals = {_ORG_PARAM.get(v.strip().lower()) for v in params.get("Тип организации", [])}
    vals.discard(None)
    if len(vals) == 1:
        return vals.pop()
    return None


# ---------- edition ----------
_EDITION_RX = re.compile(
    r"\b(?:"
    r"[А-ЯA-Z][а-яa-z]+ уровень|"
    r"standard|professional|enterprise|business|premium|ultimate|basic|lite|advanced|"
    r"essentials|datacenter|corporate|starter|gold|platinum|expert|workstation|"
    r"стандартн\w*|стандарт|профессиональн\w*|расширенн\w*|корпоративн\w* редакци\w*|"
    r"сертифицированн\w* редакци\w*|стандартн\w* редакци\w*|"
    r"рабочая станция|сервер\w*|максимальн\w*|оптимальн\w*|премиум|мини|"
    r"special edition|common edition|орел|орёл|воронеж|смоленск"
    r")\b",
    re.I,
)
# Words that look like editions but name a licence kind.
_EDITION_SKIP = re.compile(r"базов\w* лиценз|корпоративн\w* лиценз", re.I)


def edition(name: str, vendor: str, stem: str, params: dict[str, list[str]]) -> str | None:
    """Edition words found outside the stem, or the real value of «Версия»."""
    vers = [v for v in params.get("Версия", []) if v.strip().lower() not in NONE_VALUES]
    rest = strip_vendor(clean_name(name), vendor)
    if rest.lower().startswith(stem.lower()):
        rest = rest[len(stem):]
    rest = _EDITION_SKIP.sub(" ", rest)
    found: list[str] = []
    for m in _EDITION_RX.finditer(rest):
        w = m.group(0)
        w = w[0].upper() + w[1:]
        if w.lower() not in {f.lower() for f in found}:
            found.append(w)
    for v in vers:
        if v.lower() not in {f.lower() for f in found}:
            found.append(v)
    return ", ".join(found) if found else None


# ---------- bands and quantity ----------
_RX_RANGE = re.compile(r"от (\d+) до (\d+)", re.I)
_RX_FROM = re.compile(r"от (\d+)", re.I)
_RX_MINBUY = re.compile(r"Минимальная покупка:\s*от (\d+)(?: до (\d+))?", re.I)
_RX_NODES_DESC = re.compile(r"К-во узлов от (\d+) до (\d+)", re.I)
_RX_PACK_NAME = re.compile(
    r"(?:на |, )(\d+)\s*(?:пк|пользовател\w*|узл\w*|рабоч\w* мест\w*|устройств\w*|почтов\w* ящик\w*|users?|mailbox\w*)\b|,\s*(\d+)\s*$",
    re.I,
)


@dataclass
class Bands:
    band_from: int | None = None
    band_to: int | None = None
    band_unit: str | None = None  # nodes | users
    qty_min: int | None = None
    qty_max: int | None = None
    price_unit: str = "per_pack"
    pack_size: int | None = None
    notes: list[str] = field(default_factory=list)


def _ints(vals: list[str]) -> list[int]:
    out = []
    for v in vals:
        v = v.strip().replace(" ", "")
        if v.isdigit():
            out.append(int(v))
    return out


def bands(name: str, params: dict[str, list[str]], sales_notes: str, description: str) -> Bands:
    """Band of nodes or users, allowed quantity, and the price unit.

    Rule for price_unit (checked on the feed of 2026-11-25):
    - The allowed purchase quantity comes from sales_notes («Кол-во от 15 до 19 шт.»)
      or from the description («Минимальная покупка: от N до M шт.»).
    - per_unit: the offer has a band of nodes (repeated «К-во узлов», or «К-во узлов
      от X до Y» in the description), or the allowed quantity is a range wider than 1
      (for example Adobe «от 10 до 49 шт.», Kaspersky mail «от 15 до 19») and the offer
      is not a pack of more than 1 seat. The price is for one unit; the band = that range;
      the sum = price x quantity, quantity inside the band (765 offers with nodes,
      about 20,600 with a quantity range only).
    - per_pack: everything else. The price is for the whole offer. A pack size comes
      from «К-во пользователей до» or from the name («на 10 ПК», «, 50 пользователей»).
      The sum = price x number of packs (1 by default). Example: MDaemon «до 50
      пользователей», Dr.Web «на 10 ПК» with «от 1 до 1 шт.».
    """
    b = Bands()
    sn = sales_notes or ""
    m = _RX_RANGE.search(sn)
    if m:
        b.qty_min, b.qty_max = int(m.group(1)), int(m.group(2))
    else:
        m = _RX_MINBUY.search(description or "")
        if m:
            b.qty_min = int(m.group(1))
            b.qty_max = int(m.group(2)) if m.group(2) else None
        elif _RX_FROM.search(sn):
            b.qty_min = int(_RX_FROM.search(sn).group(1))
    nodes = _ints(params.get("К-во узлов", []))
    if nodes:
        b.band_from, b.band_to, b.band_unit = min(nodes), max(nodes), "nodes"
    else:
        m = _RX_NODES_DESC.search(description or "")
        if m:
            b.band_from, b.band_to, b.band_unit = int(m.group(1)), int(m.group(2)), "nodes"
    wide_qty = b.qty_min is not None and (b.qty_max is None or b.qty_max > b.qty_min)
    if b.band_unit == "nodes" and (wide_qty or b.band_from != b.band_to):
        b.price_unit = "per_unit"
        if b.qty_min is None or (b.qty_max is not None and b.qty_max <= 1):
            b.qty_min, b.qty_max = b.band_from, b.band_to
        return b
    users = _ints(params.get("К-во пользователей до", []))
    pack = users[0] if users else None
    if pack is None:
        m = _RX_PACK_NAME.search(clean_name(name))
        if m:
            pack = int(m.group(1) or m.group(2))
    if b.band_unit is None and b.qty_min is not None and b.qty_max is not None and b.qty_max > b.qty_min \
            and (pack is None or pack <= 1):
        b.price_unit = "per_unit"
        b.band_from, b.band_to, b.band_unit = b.qty_min, b.qty_max, "units"
        return b
    b.price_unit = "per_pack"
    if pack:
        b.pack_size = pack
        b.band_from, b.band_to = None, pack
        b.band_unit = b.band_unit or "users"
    elif b.band_unit == "nodes":
        b.pack_size = b.band_to
    return b


def band_label(band_from: int | None, band_to: int | None, unit: str | None, price_unit: str) -> str | None:
    """Short Russian label of a band, for display names and explain texts."""
    if band_to is None:
        return None
    word = {"nodes": "узлов", "units": "шт."}.get(unit or "", "пользователей")
    if price_unit == "per_unit" and band_from is not None and band_from != band_to:
        return f"{band_from}–{band_to} {word}"
    return f"до {band_to} {word}"


def term_label(term: int | None) -> str | None:
    if term is None:
        return None
    if term == 0:
        return "бессрочная"
    if term % 12 == 0:
        y = term // 12
        return f"{y} год" if y == 1 else (f"{y} года" if y < 5 else f"{y} лет")
    return f"{term} мес."


def display_name(name: str, *, term: int | None, band: str | None, edition_: str | None) -> str:
    """Readable name. A cut name gets the key params in brackets."""
    base = clean_name(name)
    if not is_cut(name):
        return base
    parts = [p for p in (edition_, term_label(term), band) if p and p.lower() not in base.lower()]
    return f"{base} ({', '.join(parts)})" if parts else base
