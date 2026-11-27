"""Load the YML feed into SQLite.

Usage: python -m app.catalog.ingest data/feed.xml var/catalog.sqlite

Streams the XML with iterparse (constant memory), writes to a temp file, then renames it.
"""
from __future__ import annotations

import json
import math
import os
import html
import re
import sqlite3
import sys
import time
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation

from . import names as N
from .russian import russian_info
from .search import alias_text, cyr2lat, fix_lookalikes, lat2cyr, tokens

SCHEMA = """
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE categories(id INTEGER PRIMARY KEY, parent_id INTEGER, name TEXT, path TEXT, level INTEGER);
CREATE TABLE offers(
  id TEXT PRIMARY KEY, line_id TEXT, name TEXT, display_name TEXT, article TEXT,
  vendor_code TEXT, vendor_code_lc TEXT, url_code TEXT, vendor TEXT, vendor_slug TEXT, category_id INTEGER,
  url TEXT, price TEXT, price_num REAL, available INTEGER,
  band_from INTEGER, band_to INTEGER, band_unit TEXT, qty_min INTEGER, qty_max INTEGER,
  price_unit TEXT, pack_size INTEGER, edition TEXT, license_kind TEXT, term_months INTEGER,
  org_type TEXT, delivery TEXT, product_type TEXT, sales_notes TEXT, description TEXT,
  params_json TEXT, group_id TEXT, is_russian INTEGER, russian_source TEXT, russian_rank INTEGER,
  russian_url TEXT, buyer TEXT, support_level TEXT, support_months INTEGER, purpose TEXT, arch TEXT, name_norm TEXT
);
CREATE TABLE lines(
  rid INTEGER PRIMARY KEY, line_id TEXT UNIQUE, title TEXT, vendor TEXT, vendor_slug TEXT,
  category_id INTEGER, category_path TEXT, n_offers INTEGER, n_priced INTEGER, n_available INTEGER,
  price_min TEXT, is_russian INTEGER, russian_source TEXT, product_type TEXT, boost REAL,
  russian_url TEXT, family_id TEXT, aliases TEXT
);
CREATE TABLE line_categories(line_id TEXT, category_id INTEGER, n INTEGER, PRIMARY KEY(line_id, category_id));
CREATE TABLE vocab(token TEXT PRIMARY KEY);
"""
INDEXES = """
CREATE INDEX ix_off_line ON offers(line_id);
CREATE INDEX ix_off_vc ON offers(vendor_code_lc);
CREATE INDEX ix_off_urlcode ON offers(url_code);
CREATE INDEX ix_off_url ON offers(url);
CREATE INDEX ix_off_cat ON offers(category_id);
CREATE INDEX ix_lines_vendor ON lines(vendor);
CREATE INDEX ix_lines_vslug ON lines(vendor_slug);
CREATE INDEX ix_lines_cat ON lines(category_id);
CREATE INDEX ix_lines_family ON lines(family_id);
CREATE INDEX ix_lc_cat ON line_categories(category_id);
"""
FTS = """
CREATE VIRTUAL TABLE lines_fts USING fts5(title, vendor, aliases, category, tokenize='unicode61 remove_diacritics 2', prefix='2 3');
"""

_RUS_RANK = {"registry": 1, "category": 2, "vendor": 3}



def clean_text(s: str | None) -> str:
    """A feed text with HTML entities decoded (wave 11: the feed escapes twice, so «&quot;Termidesk VDI» reached the
    client); up to 3 passes for «&amp;quot;»."""
    t = (s or "").strip()
    for _ in range(3):
        if "&" not in t:
            break
        u = html.unescape(t)
        if u == t:
            break
        t = u
    return t


def _slug(text: str) -> str:
    return re.sub(r"[^0-9a-zа-я.+#]+", "-", N.norm_key(text)).strip("-")[:90] or "x"


def _vendor_slug(vendor_url: str, url: str) -> str:
    for u in (url, vendor_url):
        m = re.match(r"https?://[^/]+/([^/]+)/", u or "")
        if m:
            return m.group(1).lower()
    return ""


def _url_code(url: str, offer_id: str) -> str | None:
    """Article-like code in the shop URL: /vendor/<code>-<id>/."""
    m = re.match(r"https?://[^/]+/[^/]+/(.*)-" + re.escape(offer_id) + r"/?$", url or "")
    if m and m.group(1):
        return m.group(1).lower()
    return None


def _price(text: str | None) -> Decimal | None:
    try:
        p = Decimal((text or "0").strip())
    except InvalidOperation:
        return None
    return p if p > 0 else None


def _category_paths(cats: dict[int, tuple[int | None, str]]) -> dict[int, tuple[str, int]]:
    out: dict[int, tuple[str, int]] = {}
    for cid in cats:
        parts, cur, seen = [], cid, set()
        while cur in cats and cur not in seen:
            seen.add(cur)
            parent, name = cats[cur]
            parts.append(name)
            cur = parent
        out[cid] = (" / ".join(reversed(parts)), len(parts))
    return out


def parse_offer(el: ET.Element, cat_paths: dict[int, tuple[str, int]]) -> dict:
    """One offer element -> a row dict with all derived fields."""
    oid = el.get("id") or ""
    params: dict[str, list[str]] = {}
    for p in el.findall("param"):
        params.setdefault(p.get("name") or "", []).append((p.text or "").strip())
    name = clean_text(el.findtext("name"))
    vendor = clean_text(el.findtext("vendor"))
    url = (el.findtext("url") or "").strip()
    vendor_code = (el.findtext("vendorCode") or "").strip() or None
    sales_notes = clean_text(el.findtext("sales_notes")) or None
    desc = clean_text(el.findtext("description")) or None
    try:
        cat = int(el.findtext("categoryId") or 0)
    except ValueError:
        cat = 0
    cpath = cat_paths.get(cat, ("", 0))[0]
    price = _price(el.findtext("price"))
    ptype_raw = (params.get("Тип продукта") or [""])[0].lower()
    product_type = "hardware" if ptype_raw.startswith("электрон") else "software"
    deliv_raw = ((params.get("Тип поставки") or params.get("Способ доставки") or [""])[0]).lower()
    delivery = "physical" if deliv_raw.startswith("физ") else "electronic"
    stem = N.product_stem(name, vendor)
    b = N.bands(name, params, sales_notes or "", desc or "")
    term = N.term_months(name, params)
    ed = N.edition(name, vendor, stem, params)
    band_txt = N.band_label(b.band_from, b.band_to, b.band_unit, b.price_unit)
    vslug = _vendor_slug(el.findtext("vendorUrl") or "", url)
    rus, rsrc, rurl = russian_info(vendor, cpath, params, N.clean_stem(stem))
    return {
        "id": oid,
        "line_id": f"{vslug or _slug(vendor)}/{_slug(stem)}",
        "stem": stem,
        "name": name,
        "display_name": N.display_name(name, term=term, band=band_txt, edition_=ed),
        "article": vendor_code or f"ID Store {oid}",
        "vendor_code": vendor_code,
        "vendor_code_lc": vendor_code.lower() if vendor_code else None,
        "url_code": _url_code(url, oid),
        "vendor": vendor,
        "vendor_slug": vslug,
        "category_id": cat,
        "url": url,
        "price": str(price) if price is not None else None,
        "price_num": float(price) if price is not None else None,
        "available": 1 if el.get("available") == "true" else 0,
        "band_from": b.band_from, "band_to": b.band_to, "band_unit": b.band_unit,
        "qty_min": b.qty_min, "qty_max": b.qty_max, "price_unit": b.price_unit, "pack_size": b.pack_size,
        "edition": ed,
        "license_kind": N.license_kind(name, params),
        "term_months": term,
        "org_type": N.org_type(name, params),
        "delivery": delivery,
        "product_type": product_type,
        "sales_notes": sales_notes,
        "description": desc,
        "params_json": json.dumps(params, ensure_ascii=False),
        "group_id": el.get("group_id"),
        "is_russian": 1 if rus else 0,
        "russian_source": rsrc,
        "russian_rank": (1 if "PROD_REESTR_NUM" in (rurl or "") else 2 if "Импортозамещение" in (rsrc or "") else 3) if rus else 9,
        "russian_url": rurl,
        "buyer": N.buyer(params, desc),
        "support_level": N.support_level(name, params),
        "support_months": N.support_months(params),
        "purpose": N.purpose(name, params),
        "arch": N.arch(params, name),
        "name_norm": " ".join(tokens(name)),
    }


OFFER_COLS = [
    "id", "line_id", "name", "display_name", "article", "vendor_code", "vendor_code_lc", "url_code", "vendor",
    "vendor_slug", "category_id", "url", "price", "price_num", "available", "band_from", "band_to", "band_unit",
    "qty_min", "qty_max", "price_unit", "pack_size", "edition", "license_kind", "term_months", "org_type",
    "delivery", "product_type", "sales_notes", "description", "params_json", "group_id", "is_russian",
    "russian_source", "russian_rank", "russian_url", "buyer", "support_level", "support_months", "purpose", "arch", "name_norm",
]


def ingest(feed_path: str, db_path: str, verbose: bool = True) -> dict:
    t0 = time.time()
    tmp = db_path + ".tmp"
    if os.path.exists(tmp):
        os.remove(tmp)
    os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
    con = sqlite3.connect(tmp)
    con.executescript("PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF;" + SCHEMA)
    cats: dict[int, tuple[int | None, str]] = {}
    cat_paths: dict[int, tuple[str, int]] | None = None
    stems: dict[str, Counter] = defaultdict(Counter)
    batch: list[tuple] = []
    n = 0
    ins = f"INSERT OR REPLACE INTO offers({','.join(OFFER_COLS)}) VALUES({','.join('?' * len(OFFER_COLS))})"
    for _, el in ET.iterparse(feed_path, events=("end",)):
        tag = el.tag
        if tag == "category":
            pid = el.get("parentId")
            cats[int(el.get("id"))] = (int(pid) if pid else None, clean_text(el.text))
            continue
        if tag != "offer":
            continue
        if cat_paths is None:
            cat_paths = _category_paths(cats)
            con.executemany(
                "INSERT INTO categories VALUES(?,?,?,?,?)",
                [(cid, p, nm, cat_paths[cid][0], cat_paths[cid][1]) for cid, (p, nm) in cats.items()],
            )
        row = parse_offer(el, cat_paths)
        stems[row["line_id"]][row["stem"]] += 1
        batch.append(tuple(row[c] for c in OFFER_COLS))
        n += 1
        el.clear()
        if len(batch) >= 5000:
            con.executemany(ins, batch)
            batch.clear()
    if batch:
        con.executemany(ins, batch)
    con.executescript(INDEXES)
    _split_series(con, stems)
    _fill_purpose(con)
    _seat_tiers(con)
    _build_lines(con, stems, cat_paths or {})
    con.execute("INSERT INTO meta VALUES('feed', ?)", (os.path.basename(feed_path),))
    con.execute("INSERT INTO meta VALUES('n_offers', ?)", (str(n),))
    con.commit()
    con.execute("VACUUM")
    con.close()
    os.replace(tmp, db_path)
    stats = _stats(db_path)
    stats["seconds"] = round(time.time() - t0, 1)
    if verbose:
        print(json.dumps(stats, ensure_ascii=False, indent=1))
    return stats


_TIER_OPEN = re.compile(r"and more|и более|и выше|\bminimum\b|\bот \d+ ", re.I)


def _seat_tiers(con: sqlite3.Connection) -> int:
    """Tier rule for a ladder of «pack» offers with no quantity range (no explicit lower bound): when the price
    FALLS as the tier grows («2 users» 216,774, «3 users» 202,323, «5 users and more» 144,516), one шт. cannot be a
    pack (a bigger pack never costs less): the price is per seat and «N users» / «К-во пользователей до» = N is the
    UPPER bound of a tier. Lower bound = the previous tier of the same ladder + 1 (1 for the first); a last tier
    named «and more» / «minimum» is open. Ladder = same line, same name with the numbers removed, same slots.
    Return the number of offers changed."""
    rows = con.execute(
        "SELECT id, line_id, name, price_num, coalesce(pack_size, 1), edition, license_kind, term_months, org_type, delivery, "
        "support_level, price_unit FROM offers WHERE price_num>0 AND (qty_max IS NULL OR qty_max=qty_min) AND "
        "((price_unit='per_pack' AND pack_size>1) OR (price_unit='per_unit' AND band_to IS NULL AND coalesce(qty_min,1)=1))").fetchall()
    groups: dict[tuple, list] = defaultdict(list)
    for r in rows:
        if r[11] == "per_unit" and N.name_pack(r[2]) != 1:
            continue  # a one-seat tier only when the name says «1 user»
        groups[(r[1], _TIER_OPEN.sub("", re.sub(r"\d+", "#", r[2])).strip(), *r[5:11])].append(r[:11])
    changed = 0
    for rs in groups.values():
        rs.sort(key=lambda r: r[4])
        if len(rs) < 2 or len({r[4] for r in rs}) < len(rs) or sum(1 for r in rs if r[4] > 1) < 2:
            continue
        if not all(b[3] < a[3] for a, b in zip(rs, rs[1:])):
            continue
        prev = 0
        for i, r in enumerate(rs):
            lo, hi = prev + 1, r[4]
            if i == len(rs) - 1 and _TIER_OPEN.search(r[2]):
                lo, hi = r[4], None
            prev = r[4]
            o = con.execute("SELECT term_months, edition FROM offers WHERE id=?", (r[0],)).fetchone()
            dn = N.display_name(r[2], term=o[0], band=N.band_label(lo, hi, "users", "per_unit"), edition_=o[1])
            con.execute("UPDATE offers SET price_unit='per_unit', pack_size=NULL, band_from=?, band_to=?, band_unit='users', "
                        "qty_min=?, qty_max=?, display_name=? WHERE id=?", (lo, hi, lo, hi, dn, r[0]))
            changed += 1
    return changed


# Vendors whose article series (the letters before the first dash) name different products. Dr.Web, measured on the
# feed of 2026-11-25: LBW = workstations «Комплексная защита» (descriptions list Windows 7/10/11, names say «ПК»),
# LBS = Server Security Suite (37 names say so; Windows Server), LBP = server platforms (all 264 descriptions list
# Windows Server, CentOS, FreeBSD), LBG = Gateway Security Suite, LBM = Mobile Security Suite, LYW = CureNet!,
# LHW / LHM = Security Space for PC / for mobile devices. One name stem («Антивирус + Центр Управления») covers
# LBP and LBS offers with 7x different prices: they must not share a line.
SERIES_SPLIT_VENDORS = {"drweb"}
_SERIES = re.compile(r"^([A-Z]{3})-")


def _split_series(con: sqlite3.Connection, stems: dict[str, Counter]) -> None:
    """A line of a SERIES_SPLIT_VENDORS vendor that holds offers of several article series is split: the biggest
    series keeps the line id, each other series gets «<line id>-<series>» and the title «<stem> (серия артикулов X)»."""
    rows = con.execute(
        f"SELECT line_id, upper(vendor_code), id FROM offers WHERE vendor_slug IN ({','.join('?' * len(SERIES_SPLIT_VENDORS))}) "
        "AND vendor_code IS NOT NULL", sorted(SERIES_SPLIT_VENDORS)).fetchall()
    by_line: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    for lid, code, oid in rows:
        m = _SERIES.match(code or "")
        if m:
            by_line[lid][m.group(1)].append(oid)
    for lid, series in by_line.items():
        big = [x for x in series if len(series[x]) >= 3]  # a single box or card stays with its product
        if len(big) < 2:
            continue
        keep = max(series, key=lambda s: (len(series[s]), s))
        stem = stems[lid].most_common(1)[0][0]
        for s, ids in series.items():
            if s == keep or s not in big:
                continue
            new = f"{lid}-{s.lower()}"
            for i in range(0, len(ids), 500):
                chunk = ids[i:i + 500]
                con.execute(f"UPDATE offers SET line_id=? WHERE id IN ({','.join('?' * len(chunk))})", (new, *chunk))
            stems[new][f"{stem} (серия артикулов {s})"] += len(ids)


_WS_NAME = re.compile(r"рабоч\w* мест|на (?:одном|одно|1) рабоч\w*", re.I)
_SRV_NAME = re.compile(r"на (?:одном |1 )?сервер\w*", re.I)


def _fill_purpose(con: sqlite3.Connection) -> None:
    """In a line where some offers have a purpose and others none, a name «на одном рабочем месте» gets
    «Рабочая станция» and «на сервере» gets «Сервер» (КриптоПро CSP 5.0: workstation 410137, 411620 against the
    server licence 197958). Lines with no purpose at all stay as they are: no new question for the client."""
    mixed = [r[0] for r in con.execute("SELECT line_id FROM offers GROUP BY line_id "
                                       "HAVING sum(purpose IS NULL) > 0 AND sum(purpose IS NOT NULL) > 0")]
    for lid in mixed:
        for oid, name in con.execute("SELECT id, name FROM offers WHERE line_id=? AND purpose IS NULL", (lid,)).fetchall():
            val = "Рабочая станция" if _WS_NAME.search(name) else "Сервер" if _SRV_NAME.search(name) else None
            if val:
                con.execute("UPDATE offers SET purpose=? WHERE id=?", (val, oid))


def _build_lines(con: sqlite3.Connection, stems: dict[str, Counter], cat_paths: dict[int, tuple[str, int]]) -> None:
    rows = con.execute(
        """SELECT line_id, vendor, vendor_slug, category_id, price_num, price, available, is_russian,
                  russian_source, russian_rank, product_type, russian_url FROM offers"""
    ).fetchall()
    agg: dict[str, dict] = {}
    for lid, vendor, vslug, cat, pnum, price, avail, rus, rsrc, rrank, ptype, rurl in rows:
        a = agg.get(lid)
        if a is None:
            a = agg[lid] = {"vendor": Counter(), "vslug": vslug, "cats": Counter(), "n": 0, "np": 0, "na": 0,
                            "pmin": None, "pmin_s": None, "rus": (9, None, None), "ptype": Counter()}
        a["vendor"][vendor] += 1
        a["cats"][cat] += 1
        a["ptype"][ptype] += 1
        a["n"] += 1
        if pnum is not None:
            a["np"] += 1
            if a["pmin"] is None or pnum < a["pmin"]:
                a["pmin"], a["pmin_s"] = pnum, price
        if avail:
            a["na"] += 1
        if rus and rrank < a["rus"][0]:
            a["rus"] = (rrank, rsrc, rurl)
    titles = {lid: N.line_title(stems[lid].most_common(1)[0][0], a["vendor"].most_common(1)[0][0]) for lid, a in agg.items()}
    l3 = _level3_aliases(con, agg, titles)
    families = _families(agg, titles)
    line_rows, lc_rows, fts_rows, vocab = [], [], [], set()
    for rid, (lid, a) in enumerate(agg.items(), start=1):
        vendor = a["vendor"].most_common(1)[0][0]
        title = titles[lid]
        cat = a["cats"].most_common(1)[0][0]
        cpath = cat_paths.get(cat, ("", 0))[0]
        # «Все товары, где есть цена, считаются в наличии» (the shop owner, 2026-11-26): price presence, not the
        # feed's available flag, ranks a line.
        boost = 5.0 * (a["np"] > 0) + 0.8 * math.log1p(a["n"])
        products = " ; ".join(l3.get(lid, [])[:12])
        line_rows.append((rid, lid, title, vendor, a["vslug"], cat, cpath, a["n"], a["np"], a["na"], a["pmin_s"],
                          1 if a["rus"][1] else 0, a["rus"][1], a["ptype"].most_common(1)[0][0], boost,
                          a["rus"][2], families[lid], products))
        for c, k in a["cats"].items():
            lc_rows.append((lid, c, k))
        all_paths = " ; ".join(cat_paths.get(c, ("", 0))[0] for c in a["cats"])
        aliases = alias_text(title, vendor, a["vslug"], products)
        fts_rows.append((rid, fix_lookalikes(title), fix_lookalikes(vendor + " " + a["vslug"]),
                         fix_lookalikes(products + " " + aliases).strip(), fix_lookalikes(all_paths)))
        vocab.update(tokens(title + " " + vendor + " " + aliases))
    con.executemany("INSERT INTO lines VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", line_rows)
    con.executemany("INSERT INTO line_categories VALUES(?,?,?)", lc_rows)
    con.executescript(FTS)
    con.executemany("INSERT INTO lines_fts(rowid, title, vendor, aliases, category) VALUES(?,?,?,?,?)", fts_rows)
    con.executemany("INSERT OR IGNORE INTO vocab VALUES(?)", [(v,) for v in vocab if len(v) >= 4])


# Words that do not make a different product inside one vendor family («MDaemon Messaging Server» = «MDaemon»).
_FAMILY_DROP = {"messaging", "server", "сервер", "почтовый", "mail", "email", "edition", "версия", "version",
                "лицензия", "лицензии", "программа", "программы", "по", "ос", "os"}
_FAMILY_CUT = {"на", "для", "с", "со", "в"}
# Edition words split offers inside a family, they do not make a new product.
_FAMILY_EDITION = re.compile(r"^(?:редакци\w*|стандартн\w*|сертифицированн\w*|расширенн\w*|профессиональн\w*|"
                             r"standard|professional|enterprise|basic|premium|ultimate)$")


def family_key(title: str, vendor: str) -> str:
    """Core product name: no vendor brand, no generic product words, no tail after на/для."""
    brand = {t for t in tokens(N.vendor_brand(vendor)) if len(t) >= 3}
    brand |= {cyr2lat(t) for t in brand} | {lat2cyr(t) for t in brand}
    words: list[str] = []
    for t in tokens(title.replace("ALSE", "Astra Linux Special Edition")):
        if t in _FAMILY_CUT and words:
            break
        if t in brand or t in _FAMILY_DROP or _FAMILY_EDITION.match(t):
            continue
        words.append(t)
    # A title made only of the brand and generic words («MDaemon», «MDaemon Messaging Server») is the
    # vendor's core product: all such lines share one family.
    return " ".join(words) or "core"


def _families(agg: dict, titles: dict[str, str]) -> dict[str, str]:
    """family_id = vendor slug + core product name. Lines with the same core share one family."""
    out = {}
    for lid, a in agg.items():
        vendor = a["vendor"].most_common(1)[0][0]
        key = family_key(titles[lid], vendor)
        out[lid] = f"{a['vslug'] or _slug(vendor)}/{_slug(key)}"
    return out


def _level3_aliases(con: sqlite3.Connection, agg: dict, titles: dict[str, str]) -> dict[str, list[str]]:
    """Level-3 category names are product names. Attach each one to the lines of its parent
    category whose title words it holds best (5-letter prefixes, look-alike letters fixed)."""
    by_cat: dict[int, list[str]] = defaultdict(list)
    for lid, a in agg.items():
        for c in a["cats"]:
            by_cat[c].append(lid)

    def keyset(text: str) -> set[str]:
        return {t[:5] for t in tokens(text) if len(t) >= 2 and t not in _GENERIC_L3}

    line_keys = {lid: keyset(t) for lid, t in titles.items()}
    out: dict[str, list[str]] = defaultdict(list)
    for name, parent in con.execute("SELECT name, parent_id FROM categories WHERE level=3"):
        lids = by_cat.get(parent)
        if not lids or not name:
            continue
        nk = keyset(name)
        if not nk:
            continue
        best, picked = 0.0, []
        for lid in lids:
            lk = line_keys[lid]
            if not lk:
                continue
            ov = len(nk & lk)
            if ov == 0:
                continue
            sc = ov / len(nk | lk)
            if sc > best:
                best, picked = sc, [lid]
            elif sc == best:
                picked.append(lid)
        if best >= 0.34:
            for lid in picked[:20]:
                out[lid].append(name.strip())
    return out


_GENERIC_L3 = {"для", "и", "на", "с", "программа", "программы", "по", "лицензия", "the", "for", "and", "of", "модуль"}


def _stats(db_path: str) -> dict:
    con = sqlite3.connect(db_path)
    q = lambda s: con.execute(s).fetchone()[0]  # noqa: E731
    sizes = [r[0] for r in con.execute("SELECT n_offers FROM lines")]
    hist = Counter()
    for s in sizes:
        hist["1" if s == 1 else "2-5" if s <= 5 else "6-20" if s <= 20 else "21-100" if s <= 100 else "101-500" if s <= 500 else ">500"] += 1
    out = {
        "offers": q("SELECT count(*) FROM offers"),
        "priced": q("SELECT count(*) FROM offers WHERE price IS NOT NULL"),
        "available": q("SELECT count(*) FROM offers WHERE available=1"),
        "per_unit": q("SELECT count(*) FROM offers WHERE price_unit='per_unit'"),
        "cut_names": q("SELECT count(*) FROM offers WHERE name LIKE '%,'"),
        "russian_offers": q("SELECT count(*) FROM offers WHERE is_russian=1"),
        "categories_with_offers": q("SELECT count(DISTINCT category_id) FROM offers"),
        "lines": q("SELECT count(*) FROM lines"),
        "lines_russian": q("SELECT count(*) FROM lines WHERE is_russian=1"),
        "line_size_hist": dict(hist),
        "db_mb": round(os.path.getsize(db_path) / 1e6, 1),
    }
    con.close()
    return out


def main(argv: list[str]) -> None:
    if len(argv) != 3:
        print(__doc__)
        sys.exit(2)
    ingest(argv[1], argv[2])


if __name__ == "__main__":
    main(sys.argv)
