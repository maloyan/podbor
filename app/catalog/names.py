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
    r"базов\w* лиценз\w*|нов\w* лиценз\w*|лиценз\w*|продлени\w*|cross-?grade|перекрестн\w*|"
    r"подписк\w*|обновлени\w*|техподдержк\w*|техническ\w* поддержк\w*|"
    r"сертификат\w*|бессрочн\w*|subscription|license|renewal|upgrade|"
    r"на \d+ (?:год|года|лет|мес)|\d+ (?:пк|пользовател\w*|узл\w*)|"
    r"количеств\w*|по кол-ву|версия на|для академическ\w*|для образовательн\w*|"
    r"для коммерческ\w*|для государствен\w*"
    r")(?=\s|$|[,.;)])",
    re.I,
)
# «КриптоПро CSP 5.0: годовая лицензия», «… Серверная лицензия»: the qualifier is the licence, not the product.
_QUAL_LIC = re.compile(r"[\s:]+(?:годов|серверн|клиентск)\w* лиценз", re.I)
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
    q = _QUAL_LIC.search(n)
    if q and 3 <= q.start() < cut:
        cut = q.start()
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
    return _versioned(stem, n)


_VER = r"\d+(?:\.\d+)+"
_RX_VERSII = re.compile(r"(?<![Дд]ля)\s+версии\s+(" + _VER + r")\b", re.I)


def _versioned(stem: str, name: str) -> str:
    """One product name per version («КриптоПро CSP 5.0»):
    - «<stem> версии 5.0» -> «<stem> 5.0»;
    - a stem with no version whose bracket text names the same product with a dotted version
      («КриптоПро CSP (бессрочная лицензия СКЗИ КриптоПро CSP 5.0)») or «… СКЗИ версии 5.0» (a support
      certificate of that version) gets that version: the offer belongs to the line of that version."""
    stem = _RX_VERSII.sub(r" \1", stem)
    if re.search(r"\d", stem) or len(stem) < 3:
        return stem
    rest = name[len(stem):] if name.lower().startswith(stem.lower()) else name
    m = re.search(r"(?<!\bс )(?<!\bдля )(?<!пользователей )" + re.escape(stem) + r"\s+(" + _VER + r")\b", rest, re.I)
    if not m and "(" in rest:  # a support certificate of one version, not one «из состава» another product
        m = re.search(r"\(\s*сертификат\w*(?:(?!из состава)[^()])*?\b(?:скзи|по)\s+версии\s+(" + _VER + r")\b", rest, re.I)
    return f"{stem} {m.group(1)}" if m else stem


_LEGAL = re.compile(r"\b(?:ltd|inc|llc|gmbh|corp|corporation|co|pvt|ооо|ао|пао|зао|программы и лицензии)\b\.?", re.I)


def vendor_brand(vendor: str) -> str:
    """Vendor name without quotes and legal forms: «АО «Р7»» -> Р7."""
    v = re.sub(r"[«»\"]", "", vendor)
    v = _LEGAL.sub(" ", v)
    return re.sub(r"[\s,.]+", " ", v).strip()


_LEGAL_HEAD = re.compile(r"^(?:ООО|АО|ЗАО|ПАО|ОАО|ИП|НПО|ФГУП)\s*(?:«[^»]{1,60}»|\"[^\"]{1,60}\")\s*", re.I)
_CO_WORDS = {"systems", "software", "technologies", "technology", "inc", "ltd", "llc", "gmbh", "corporation", "corp", "group"}


def clean_stem(stem: str) -> str:
    """Drop a legal-form head («ООО «Мультифактор» Multifactor» -> «Multifactor») and a doubled
    company name («CommuniGate Systems CommuniGate Pro» -> «CommuniGate Pro»)."""
    s = _LEGAL_HEAD.sub("", stem).strip() or stem
    words = s.split()
    if len(words) >= 3 and words[1].lower().strip(".,") in _CO_WORDS and words[2].lower() == words[0].lower():
        s = " ".join(words[2:])
    return s


def line_title(stem: str, vendor: str) -> str:
    """Stem with the vendor brand in front when the stem does not name the vendor.

    No brand in front when the stem had a legal-form head or a doubled company name
    («CommuniGate Systems CommuniGate Pro» of the vendor «АО «СБК»» -> «CommuniGate Pro»).
    """
    from .search import cyr2lat, lat2cyr, tokens

    cleaned = clean_stem(stem)
    words = cleaned.split()
    if cleaned != stem or (len(words) >= 2 and words[1].lower().strip(".,") in _CO_WORDS):
        return cleaned  # the stem already names its maker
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
# Legalization of unlicensed copies (Microsoft GGK / GGWA «Get Genuine»): not a new licence for a new buyer.
_RX_LEGAL = re.compile(r"легализац|\bGGK\b|\bGGWA\b|get genuine", re.I)

_PARAM_KIND = {
    "полная версия": "new", "базовая": "new", "лицензия": "new",
    "подписка": "subscription", "продление": "renewal", "обновление": "upgrade",
    "техподдержка": "support", "перекрестное обновление": "crossgrade",
}


def license_kind(name: str, params: dict[str, list[str]]) -> str:
    """Licence kind from the name first, then from the param «Тип лицензии»."""
    n = name
    if _RX_LEGAL.search(n):
        return "legalization"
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


# Wave 12 (R04b item P): «на 1 год с правом бессрочного использования» (Р7-Офис, Granulex) IS a perpetual right
_RX_PERP_RIGHT = re.compile(r"с\s+правом\s+(?:последующего\s+)?бессрочн", re.I)
PERPETUAL_RIGHT_TEXT = ("лицензия на 1 год с правом бессрочного использования: по окончании года пользоваться "
                        "программой можно бессрочно")
# «, 1 год» / «(2 года)» / «— 3 года» with no «на» (Kaiten «(версия Стандарт), 1 год»)
_RX_TERM_Y_BARE = re.compile(r"(?:,|\(|—|-)\s*(\d{1,2})\s*(?:год|года|лет)\b", re.I)
_RX_TERM_YEARLY = re.compile(r"(?<![а-яё])годов(?:ая|ой|ую|ые)(?![а-яё])", re.I)


def perpetual_right(name: str) -> bool:
    """True for «на 1 год с правом бессрочного использования»: the feed's own words for a perpetual right."""
    return bool(_RX_PERP_RIGHT.search(name or ""))


def term_months(name: str, params: dict[str, list[str]]) -> int | None:
    """Term in months; 0 = бессрочная (also «с правом бессрочного использования»); None = unknown."""
    if perpetual_right(name):
        return 0
    m = _RX_TERM_Y.search(name)
    if m:
        return int(m.group(1)) * 12
    m = _RX_TERM_M.search(name)
    if m and int(m.group(1)) <= 120:
        return int(m.group(1))
    if _RX_PERP.search(name):
        return 0
    m = _RX_TERM_Y_BARE.search(name)
    if m and 0 < int(m.group(1)) <= 10:
        return int(m.group(1)) * 12
    if _RX_TERM_YEARLY.search(name) and not re.search(r"техническ\w* поддержк|сертификат", name, re.I):
        return 12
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
    r"рабочая станция|серверн\w*|server|максимальн\w*|оптимальн\w*|премиум|мини|"
    r"special edition|common edition|орел|орёл|воронеж|смоленск|усиленн\w*|домашн\w* редакци\w*"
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
    # One name per edition: Astra «Усиленный» = «Воронеж», «Максимальный» = «Смоленск», «Базовый» = «Орел».
    canon: list[str] = []
    stem_l = stem.lower().replace("»", "").replace("«", "")
    for f in found:
        c = edition_synonym(f, vendor, name)
        cl = c.lower()
        # «Стандартный уровень» is a support level, «Рабочая станция» / «Серверная» a purpose: own slots.
        if cl in stem_l or cl.endswith(" уровень") or cl == "рабочая станция" or cl.startswith("сервер") or cl == "server":
            continue
        if c.lower() not in {x.lower() for x in canon}:
            canon.append(c)
    return ", ".join(canon) if canon else None


EDITION_SYNONYMS = {
    "усиленный": "Воронеж", "усиленная": "Воронеж", "максимальный": "Смоленск", "максимальная": "Смоленск",
    "базовый": "Орел", "орёл": "Орел", "орел": "Орел", "воронеж": "Воронеж", "смоленск": "Смоленск",
}
# The literal Astra edition names: these stay as they are for every vendor (Панорама «для Astra Linux … Смоленск»).
_ASTRA_LITERAL = {"орел", "воронеж", "смоленск"}
_ASTRA_RX = re.compile(r"astra|астра", re.I)


def is_astra(vendor: str | None, name: str | None = None) -> bool:
    """True for the lines of the vendor Группа Астра (Astra Linux): the only lines where «Максимальный» = «Смоленск».
    A product of another vendor «для Astra Linux» is not one: its «базовая» edition is its own."""
    return bool(_ASTRA_RX.search(vendor or ""))


def edition_synonym(word: str, vendor: str | None, name: str | None = None) -> str:
    """Wave 12 (R04b item 1): the Astra alias table («Максимальный» = «Смоленск», «Усиленный» = «Воронеж», «Базовый»
    = «Орел») applies ONLY to Astra lines. A global table gave Secret Net Studio 8 («максимальная защита») the made-up
    edition «Смоленск». A literal Astra name keeps its one spelling everywhere."""
    key = str(word).lower().replace("ё", "е")
    if key in _ASTRA_LITERAL:
        return EDITION_SYNONYMS[key]
    if key in EDITION_SYNONYMS and is_astra(vendor, name):
        return EDITION_SYNONYMS[key]
    return word


# ---------- bands and quantity ----------
_RX_RANGE = re.compile(r"от (\d+) до (\d+)", re.I)
_RX_FROM = re.compile(r"от (\d+)", re.I)
_RX_MINBUY = re.compile(r"Минимальная покупка:\s*от (\d+)(?: до (\d+))?", re.I)
_RX_NODES_DESC = re.compile(r"К-во узлов от (\d+) до (\d+)", re.I)
_RX_PACK_NAME = re.compile(
    r"(?:на |для |, )(\d+)\s*(?:пк|пользовател\w*|узл\w*|рабоч\w* мест\w*|рабоч\w* станц\w*|компьютер\w*|"
    r"устройств\w*|почтов\w* ящик\w*|users?|mailbox\w*|workstations?|актив\w*|объект\w*|хост\w*|"
    r"(?<=\d )лицензи(?:й|и|ю|я))\b",
    re.I,
)
# A bundle of N seats or devices sold as ONE шт. (feed of 2026-11-25: AnyDesk «bundle of 100», Radmin «Пакет из 50
# лицензий», Retrospect «10-Pack», TSFactory «25 Pack», Lingvo «пакет из 5 лицензий», ZBrush «пакет из 10 лицензий»).
_RX_BUNDLE = re.compile(r"\bbundle of (\d+)\b|\bpack of (\d+)\b|пакет\w* из (\d+)\b|\b(\d+)[- ]?pack\b", re.I)
_RX_PER_ONE = re.compile(r"цена за 1 (?:лиценз|шт)|price per (?:1 )?licen", re.I)
_RX_PER_SEAT = re.compile(r"\bper user\b|цена за (?:1 )?пользовател", re.I)
_RX_SEAT_MIN = re.compile(r"(?:minimum|from|от) (\d+) (?:users?|пользовател)", re.I)
# Upper limit of the quantity input on a shop page when the feed gives no maximum.
SHOP_MAX_QTY = 9999


@dataclass
class Bands:
    band_from: int | None = None
    band_to: int | None = None
    band_unit: str | None = None  # nodes | users | units
    qty_min: int | None = None
    qty_max: int | None = None
    price_unit: str = "per_unit"
    pack_size: int | None = None
    notes: list[str] = field(default_factory=list)


def _ints(vals: list[str]) -> list[int]:
    out = []
    for v in vals:
        v = v.strip().replace(" ", "")
        if v.isdigit():
            out.append(int(v))
    return out


def name_pack(name: str) -> int | None:
    """Seats in the name: «на 10 ПК», «, 50 пользователей», «для 10 пользователей»; or a bundle of N: «(bundle of
    100)», «Пакет из 50 лицензий», «10-Pack», «25 Pack», «pack of 5» (wave 9: AnyDesk «Additional Managed Devices
    (bundle of 100)» is ONE шт. = 100 devices, never a price per device). «цена за 1 лицензию» next to «10 Pack» means
    a price per licence, so no pack."""
    n = clean_name(name)
    m = _RX_PACK_NAME.search(n)
    if m:
        return int(m.group(1))
    if _RX_PER_ONE.search(n):
        return None
    m = _RX_BUNDLE.search(n)
    if m:
        return int(next(x for x in m.groups() if x))
    return None


def bands(name: str, params: dict[str, list[str]], sales_notes: str, description: str) -> Bands:
    """Band of nodes or users, allowed quantity, and the price unit.

    Rule (feed of 2026-11-25, checked on 40 shop pages, table in docs/PRICE_UNIT.md):
    - The feed price is ALWAYS the price of one cart unit («шт.»). On all 39 pages with a
      price the page shows the same price «₽/шт» (live drift <= 0.3 %) and the quantity
      input has the bounds of the feed: «Кол-во от A до B шт.» / «Минимальная покупка:
      от A до B шт.» -> min A, max B; «от A шт.» or nothing -> min A (or 1), max 9999.
      JSON-LD eligibleQuantity, when present, equals the same range.
    - The only question is what ONE шт. covers:
      per_unit = one шт. is one seat (node, user, device, piece). This holds when the
        allowed quantity is a range wider than 1 (15..19, 50..99): the range is the band
        and «К-во пользователей до» is only its upper end, not a pack. It also holds when
        the quantity is open (no maximum) and the name gives no pack of more than 1 seat
        («на 1 ПК», hardware, most named licences). total = price x quantity.
      per_pack = one шт. covers N seats: the quantity is fixed at 1 (or open) and the name
        or «К-во пользователей до» or a single «К-во узлов» value holds N > 1 (Dr.Web «на 10
        ПК», от 1 до 1 шт.; MDaemon «30 пользователей»). The pack covers N; the client's
        «на 50 сотрудников» means the smallest pack that covers 50, quantity 1.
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
    if b.qty_min is None:
        b.qty_min = 1
    nodes = _ints(params.get("К-во узлов", []))
    if nodes:
        b.band_from, b.band_to, b.band_unit = min(nodes), max(nodes), "nodes"
    else:
        m = _RX_NODES_DESC.search(description or "")
        if m:
            b.band_from, b.band_to, b.band_unit = int(m.group(1)), int(m.group(2)), "nodes"
    wide_qty = b.qty_max is not None and b.qty_max > b.qty_min
    users = _ints(params.get("К-во пользователей до", []))
    if b.band_unit == "nodes" and (wide_qty or b.band_from != b.band_to):
        b.price_unit = "per_unit"
        if not wide_qty:
            b.qty_min, b.qty_max = b.band_from, b.band_to
        return b
    if wide_qty:
        b.price_unit = "per_unit"
        b.band_from, b.band_to = b.qty_min, b.qty_max
        b.band_unit = b.band_unit or ("users" if users else "units")
        return b
    if b.qty_max is None and b.qty_min > 1 and b.band_unit != "nodes":
        # Open top tier «Кол-во от 2500 шт.»: the shop sells from 2500 шт. up, one шт. = one seat (SPAMfighter 38676:
        # page 640 ₽/шт, quantity input 2500..9999). Not a pack of 2500.
        b.price_unit = "per_unit"
        b.band_from, b.band_to = b.qty_min, None
        b.band_unit = "users" if users else "units"
        return b
    if _RX_PER_SEAT.search(name) and b.qty_max is None:
        # «Minimum 5 users Yearly Plan per user», «from 21 user, per user»: a price per seat with a minimum.
        m = _RX_SEAT_MIN.search(name)
        lo = int(m.group(1)) if m else b.qty_min
        b.price_unit = "per_unit"
        b.qty_min = max(b.qty_min, lo)
        b.band_from, b.band_to, b.band_unit = b.qty_min, None, "users"
        return b
    pack = users[0] if users else name_pack(name)
    if pack is None and b.band_unit == "nodes":
        pack = b.band_to
    if pack and pack > 1:
        b.price_unit = "per_pack"
        b.pack_size = pack
        b.band_from, b.band_to = None, pack
        b.band_unit = b.band_unit or "users"
        return b
    b.price_unit = "per_unit"
    b.band_from = b.band_to = None
    b.band_unit = "units"
    return b


# ---------- buyer (legal entity or private person) ----------
_RX_CLIENT = re.compile(r"Тип клиента:\s*([^•\n]+)", re.I)


def buyer(params: dict[str, list[str]], description: str | None) -> str | None:
    """legal | private | any | None from «Тип клиента» (description) and «Пользователь» (param).

    On the feed of 2026-11-25 both sources agree on every offer. НКО counts as legal.
    None = the feed does not say (about 84 % of offers): not a filter, ask the manager.
    """
    vals: set[str] = set()
    m = _RX_CLIENT.search(description or "")
    if m:
        vals.update(v.strip().lower() for v in m.group(1).split(","))
    vals.update(v.strip().lower() for v in params.get("Пользователь", []))
    vals -= NONE_VALUES
    legal = bool(vals & {"юрлицо", "нко"})
    private = "физлицо" in vals
    if legal and private:
        return "any"
    if legal:
        return "legal"
    if private:
        return "private"
    return None


BUYER_NOTES = {
    "legal": "Позиция для юридических лиц: физическому лицу её не продают, нужен вариант для физлиц или менеджер.",
    "private": "Позиция для физических лиц (домашнее использование): для организации нужен корпоративный вариант.",
    "any": "Позицию можно купить и юридическому, и физическому лицу.",
}


# ---------- support level, support term, purpose, architecture ----------
_RX_SUPPORT_LEVEL = re.compile(r"(стандартн|привилегированн|базов|расширенн)\w*\s+(?:уровн\w*\s+)?(?:тех\w*\s*)?поддержк", re.I)


_RX_LEVEL = re.compile(r"(стандартн|привилегированн|базов|расширенн)\w*\s+уровень", re.I)
_RX_PURPOSE = [("Рабочая станция", re.compile(r"рабоч\w* станци|workstation|desktop", re.I)),
               ("Сервер", re.compile(r"\bсерверн\w*|для сервер\w*|\bserver\b", re.I))]
_RX_ARCH = [("x86-64", re.compile(r"[xх]86[-_ ]?64|amd64", re.I)), ("ARMv8", re.compile(r"aarch64|armv8|\barm\b", re.I)),
            ("Эльбрус", re.compile(r"эльбрус|e2k", re.I))]


def support_level(name: str, params: dict[str, list[str]]) -> str | None:
    """«Стандартная» | «Привилегированная» | «Базовая» | «Расширенная» from «Тип техподдержки» or the name."""
    for v in params.get("Тип техподдержки", []):
        if v.strip().lower() not in NONE_VALUES:
            return v.strip()
    m = _RX_SUPPORT_LEVEL.search(name) or _RX_LEVEL.search(name)
    if m:
        return {"стандартн": "Стандартная", "привилегированн": "Привилегированная",
                "базов": "Базовая", "расширенн": "Расширенная"}[m.group(1).lower()]
    return None


def support_months(params: dict[str, list[str]]) -> int | None:
    for v in params.get("Срок техподдержки", []):
        m = re.match(r"(\d+)\s*мес", v.strip().lower())
        if m:
            return int(m.group(1))
        m = re.match(r"(\d+)\s*(?:год|года|лет)", v.strip().lower())
        if m:
            return int(m.group(1)) * 12
    return None


def purpose(name: str, params: dict[str, list[str]]) -> str | None:
    """Most specific «Назначение» value (Рабочая станция, Сервер с 2 сокетами + ВМ, ...)."""
    vals = [v.strip() for v in params.get("Назначение", []) if v.strip().lower() not in NONE_VALUES]
    if vals:
        return max(vals, key=len)
    for label, rx in _RX_PURPOSE:
        if rx.search(name):
            return label
    return None


def arch(params: dict[str, list[str]], name: str = "") -> str | None:
    vals = [v.strip() for v in params.get("Совместимая архитектура/платформа", []) if v.strip().lower() not in NONE_VALUES]
    if vals:
        return ", ".join(vals)
    found = [label for label, rx in _RX_ARCH if rx.search(name)]
    return ", ".join(found) if found else None


def band_label(band_from: int | None, band_to: int | None, unit: str | None, price_unit: str) -> str | None:
    """Short Russian label of a band, for display names and explain texts."""
    word = {"nodes": "узлов", "units": "шт."}.get(unit or "", "пользователей")
    if band_to is None:
        return f"от {band_from} {word}" if price_unit == "per_unit" and band_from and band_from > 1 else None
    if price_unit == "per_unit" and band_from is not None and band_from != band_to:
        return f"{band_from}–{band_to} {word}"
    if price_unit == "per_pack":
        return f"пакет на {band_to} {word}"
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


# ---------- platforms (description «Платформа: a/b/c», name words «для Linux», «for Windows», «для Microsoft Exchange») ----------
_RX_PLATFORM_DESC = re.compile(r"Платформа:\s*([^•\n]+)", re.I)
# (family or specific label, pattern); a raw value can give a family AND a specific distro («AstraLinux» -> Linux, Astra Linux)
PLATFORM_RULES: list[tuple[str, re.Pattern]] = [
    ("Windows", re.compile(r"windows|\bwin(?:32|64)?\b", re.I)),
    ("Linux", re.compile(r"linux|centos|debian|ubuntu|red ?hat|\brhel\b|suse|альт|alt ?linux|astra|ред ос|red os|рос[аa]\b|rosa|"
                         r"мсвсфера|эльбрус|oracle linux|fedora|гослинукс|calculate|\bальт\b", re.I)),
    ("Astra Linux", re.compile(r"astra|астра", re.I)),
    ("Ред ОС", re.compile(r"ред ?ос|red ?os", re.I)),
    ("Альт", re.compile(r"\bальт\b|alt ?linux|альт \d|альт сп", re.I)),
    ("FreeBSD", re.compile(r"freebsd", re.I)),
    ("macOS", re.compile(r"mac ?os|\bos ?x\b|\bmac\b|для mac", re.I)),
    ("Android", re.compile(r"android", re.I)),
    ("iOS", re.compile(r"\bios\b|ipados|iphone", re.I)),
    ("Аврора", re.compile(r"аврора|aurora", re.I)),
]
_RX_PLATFORM_NAME = re.compile(r"(?:для|for|под)\s+(?:почтов\w+ серверов\s+)?(?:microsoft\s+|ms\s+)?"
                               r"(windows|linux|mac ?os|macos|mac|android|ios|astra linux|exchange|freebsd)\b", re.I)


def platforms(name: str, description: str | None, params: dict[str, list[str]] | None = None) -> list[str]:
    """OS platforms an offer runs on: families (Windows, Linux, macOS, Android, iOS, FreeBSD, Аврора) and named
    Russian distros (Astra Linux, Ред ОС, Альт); «Exchange» when the name says «для (Microsoft) Exchange».
    Sources: the description «Платформа:» value, then platform words of the name. [] = unknown."""
    raw: list[str] = []
    m = _RX_PLATFORM_DESC.search(description or "")
    if m:
        raw += [x.strip() for x in re.split(r"[/,;]", m.group(1)) if x.strip()]
    for v in (params or {}).get("Совместимая архитектура/платформа", []):
        if v.strip().lower() not in NONE_VALUES:
            raw.append(v.strip())
    for m2 in _RX_PLATFORM_NAME.finditer(name or ""):
        raw.append(m2.group(1))
    out: list[str] = []
    for r in raw:
        if re.search(r"exchange", r, re.I):
            out += ["Windows", "Exchange"]
            continue
        for label, rx in PLATFORM_RULES:
            if rx.search(r):
                out.append(label)
    return list(dict.fromkeys(out))


_HINT_MAP = {"exchange": ["Exchange", "Windows"], "windows": ["Windows"], "win": ["Windows"], "виндовс": ["Windows"],
             "linux": ["Linux"], "линукс": ["Linux"], "astra": ["Astra Linux"], "астра": ["Astra Linux"],
             "ред ос": ["Ред ОС"], "red os": ["Ред ОС"], "альт": ["Альт"], "macos": ["macOS"], "mac": ["macOS"],
             "мак": ["macOS"], "android": ["Android"], "андроид": ["Android"], "ios": ["iOS"], "freebsd": ["FreeBSD"],
             "аврора": ["Аврора"]}
_FAMILY = {"Astra Linux": "Linux", "Ред ОС": "Linux", "Альт": "Linux", "Exchange": "Windows"}


def platform_hint(words: list[str] | None) -> list[str]:
    """Client words («Exchange», «Windows», «Astra») -> platform labels, the specific ones first."""
    out: list[str] = []
    for w in words or []:
        low = w.lower().replace("ё", "е").strip()
        for k, v in _HINT_MAP.items():
            if k in low:
                out += v
    return list(dict.fromkeys(out))


def platform_fit(have: list[str], want: list[str]) -> int:
    """2 = the offer names a hinted platform (or its family for a distro hint); 1 = unknown platform;
    0 = known platforms and none of them is a hinted one (a Linux mail server for an Exchange shop)."""
    if not want:
        return 1
    if not have:
        return 1
    if set(have) & set(want):
        return 2
    fam = {_FAMILY.get(w, w) for w in want}
    if set(have) & fam:  # the family only: 2 for a family hint, 1 for a distro hint («Linux» for «Astra»)
        return 2 if any(_FAMILY.get(w, w) == w for w in want if _FAMILY.get(w, w) in set(have)) else 1
    return 0



def pack_claim_ok(offers: list, n: int, per_unit_ok: bool = True) -> bool:
    """Wave 12 (R04b item 6): a statement «линейка X на N пользователей» is true only when an offer of the line sells
    exactly N: a pack of N, a per-unit band that holds N, or (per_unit_ok) a per-unit offer with no band. A claim
    about a pack or band size («линейка на 3 пользователя») passes per_unit_ok=False. Mathcad: packs of 10, 25, 50 …
    → no 3-seat pack, the statement is cut."""
    def get(o, k):
        return o.get(k) if isinstance(o, dict) else getattr(o, k, None)
    for o in offers or []:
        unit = get(o, "price_unit")
        pack = get(o, "pack_size")
        lo, hi = get(o, "band_from"), get(o, "band_to")
        if unit == "per_pack":
            if (pack or hi) and int(pack or hi) == int(n):
                return True
            continue
        if lo is None and hi is None:
            if per_unit_ok:
                return True
            continue
        if (lo is None or int(lo) <= n) and (hi is None or n <= int(hi)):
            return True
    return False
