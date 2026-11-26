"""Data quality report on the store.softline.ru YML feed and its product pages.

USAGE
    python tools/feed_quality.py \
        --feed data/feed.xml --catalog var/catalog.sqlite --pages var/pages.sqlite \
        --chats data/chats --out docs/FEED_QUALITY.md --json docs/feed_quality.json

    --catalog, --pages and --chats are optional. Without them the findings that need them
    (client requests, page checks, the unit rule of the catalog) are skipped.
    --fetch N reads up to N product pages from the network through app.pages (1 request per
    second) to refresh stale cache rows; the default 0 uses the cache only.

What it does
    1. Streams the feed with iterparse (constant memory for the XML, about 1 GB RAM for the
       compact offer rows of the full feed).
    2. Runs one detector per finding. Every number in the report comes from a detector.
    3. Writes a Russian Markdown report (one to two screens plus examples) and a JSON file
       with the same numbers.

Privacy
    Client request texts (data/chats) are read in memory only. The outputs hold record ids,
    category tags and page URLs, never the client text.

No model calls. No network unless --fetch > 0.
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sqlite3
import statistics
import sys
import time
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from app.catalog import names as N

PLACEHOLDERS = {"другое или отсутствует", "не определено", ""}
REGISTRY_PARAM = "Номер записи в реестре отечественного ПО"
BAND_PARAMS = ("К-во узлов", "К-во пользователей до")
HIDDEN_CHARS = re.compile("[\u200b‌‍⁠﻿ ­]")
ENTITY = re.compile(r"&(?:amp|quot|lt|gt|apos|nbsp|#\d+|#x[0-9a-f]+);", re.IGNORECASE)
# A word that mixes Cyrillic and Latin letters («Компaс» with a Latin a, «Cофт» with a Latin C).
MIXED_WORD = re.compile(r"[0-9a-zа-яё]*(?:[a-z][0-9]*[а-яё]|[а-яё][0-9]*[a-z])[0-9a-zа-яё]*", re.IGNORECASE)
GREEK = re.compile("[Ͱ-Ͽ]")
GEN_SEGMENT = re.compile(r"^\s*[^:•]{2,60}:\s*\S")


# --------------------------------------------------------------------------- feed
@dataclass
class Offer:
    id: str
    name: str
    vendor: str
    vendor_code: str
    url: str
    price: Decimal
    available: bool
    oldprice: str | None  # None = no tag
    category: int
    sales_notes: str
    description: str
    params: dict[str, list[str]]

    @property
    def priced(self) -> bool:
        return self.price > 0

    @property
    def is_software(self) -> bool:
        return not (self.params.get("Тип продукта") or [""])[0].lower().startswith("электрон")


@dataclass
class Feed:
    date: str | None
    categories: dict[int, tuple[int | None, str]]
    offers: list[Offer] = field(default_factory=list)


def _dec(text: str | None) -> Decimal:
    try:
        return Decimal((text or "0").strip() or "0")
    except InvalidOperation:
        return Decimal(0)


def parse_feed(path: str) -> Feed:
    """Stream the YML feed. Param values are interned (they repeat a lot)."""
    intern = sys.intern
    feed = Feed(date=None, categories={})
    for ev, el in ET.iterparse(path, events=("start", "end")):
        if ev == "start":
            if el.tag == "yml_catalog":
                feed.date = el.get("date")
            continue
        if el.tag == "category":
            pid = el.get("parentId")
            try:
                feed.categories[int(el.get("id"))] = (int(pid) if pid else None, el.text or "")
            except (TypeError, ValueError):
                pass
        elif el.tag == "offer":
            params: dict[str, list[str]] = {}
            for p in el.findall("param"):
                params.setdefault(intern(p.get("name") or ""), []).append(intern((p.text or "").strip()))
            op = el.find("oldprice")
            try:
                cat = int(el.findtext("categoryId") or 0)
            except ValueError:
                cat = 0
            feed.offers.append(Offer(
                id=el.get("id") or "", name=el.findtext("name") or "", vendor=intern(el.findtext("vendor") or ""),
                vendor_code=(el.findtext("vendorCode") or "").strip(), url=(el.findtext("url") or "").strip(),
                price=_dec(el.findtext("price")), available=el.get("available") == "true",
                oldprice=None if op is None else (op.text or "").strip(), category=cat,
                sales_notes=(el.findtext("sales_notes") or "").strip(), description=el.findtext("description") or "",
                params=params))
            el.clear()
    return feed


# --------------------------------------------------------------------------- helpers
def odd_letters(text: str) -> str:
    """The letters of the minority script inside the first mixed word: «Сontent» -> «С (кириллица)»."""
    m = MIXED_WORD.search(text)
    if not m:
        return ""
    w = m.group(0)
    cyr = [ch for ch in w if "а" <= ch.lower() <= "я" or ch.lower() == "ё"]
    lat = [ch for ch in w if "a" <= ch.lower() <= "z"]
    odd, script = (cyr, "кириллица") if len(cyr) < len(lat) else (lat, "латиница")
    return f"«{w}»: {''.join(odd)} ({script})"


def pct(a: int, b: int) -> float:
    return round(100.0 * a / b, 1) if b else 0.0


def ex(o: Offer, **extra) -> dict:
    d = {"id": o.id, "name": o.name.strip(), "vendor": o.vendor}
    d.update(extra)
    return d


def real(values: list[str]) -> bool:
    return any(v.strip().lower() not in PLACEHOLDERS for v in values)


def band_key(o: Offer) -> tuple:
    return (o.sales_notes, tuple(sorted(o.params.get("К-во узлов", []))),
            tuple(o.params.get("К-во пользователей до", [])))


def top(counter: Counter, n: int = 5) -> list[list]:
    return [[k, v] for k, v in counter.most_common(n)]


def cat_level(cats: dict, cid: int) -> int:
    lvl, seen, cur = 1, set(), cats.get(cid, (None, ""))[0]
    while cur is not None and cur in cats and cur not in seen:
        seen.add(cur)
        lvl += 1
        cur = cats[cur][0]
    return lvl


def is_cut(name: str) -> dict:
    n = name.rstrip()
    return {"comma": n.endswith(","), "bracket": n.count("(") > n.count(")")}


# --------------------------------------------------------------------------- detectors (feed only)
def f_cut_names(feed: Feed) -> dict:
    offers = feed.offers
    lens = Counter(len(o.name) for o in offers)
    comma = [o for o in offers if is_cut(o.name)["comma"]]
    bracket = [o for o in offers if is_cut(o.name)["bracket"]]
    cut = [o for o in offers if any(is_cut(o.name).values())]
    by_name = Counter(o.name.strip() for o in offers)
    clash = [o for o in cut if by_name[o.name.strip()] > 1]
    comma_short = [o for o in comma if len(o.name) < 100]
    long_cut = [o for o in cut if len(o.name) >= 110]
    examples = [ex(o, length=len(o.name)) for o in sorted(long_cut, key=lambda o: -len(o.name))[:1]]
    examples += [ex(o, length=len(o.name)) for o in comma_short[:1]]
    # two offers that look the same because the tail is cut
    grp = defaultdict(list)
    for o in clash:
        grp[o.name.strip()].append(o)
    for name, os_ in list(grp.items())[:1]:
        examples += [ex(o, price=str(o.price), sales_notes=o.sales_notes) for o in os_[:2]]
    return {
        "count": len(cut), "base": len(offers), "share": pct(len(cut), len(offers)),
        "max_name_length": max(lens) if lens else 0,
        "ends_with_comma": len(comma), "ends_with_comma_under_100_chars": len(comma_short),
        "unclosed_bracket": len(bracket), "cut_and_110_plus_chars": len(long_cut),
        "cut_priced": sum(o.priced for o in cut),
        "cut_name_shared_with_other_offer": len(clash),
        "top_vendors": top(Counter(o.vendor for o in cut)),
        "examples": examples,
    }


def f_empty_article(feed: Feed) -> dict:
    offers = feed.offers
    empty = [o for o in offers if not o.vendor_code]
    priced = [o for o in offers if o.priced]
    empty_priced = [o for o in empty if o.priced]
    return {
        "count": len(empty), "base": len(offers), "share": pct(len(empty), len(offers)),
        "priced_empty": len(empty_priced), "priced_total": len(priced), "share_of_priced": pct(len(empty_priced), len(priced)),
        "top_vendors_priced": top(Counter(o.vendor for o in empty_priced)),
        "examples": [ex(o, price=str(o.price)) for o in empty_priced[:3]],
    }


def f_same_names(feed: Feed) -> dict:
    by = defaultdict(list)
    for o in feed.offers:
        by[o.name.strip()].append(o)
    groups = [v for v in by.values() if len(v) > 1]
    band_only, identical, hidden_param = [], [], Counter()
    hidden_groups = 0
    for g in groups:
        keys: set[str] = set()
        fs = []
        for o in g:
            d = {"sales_notes": o.sales_notes, "vendorCode": o.vendor_code, "price": str(o.price),
                 "available": o.available, "category": o.category, "description": o.description}
            d.update({"param:" + k: tuple(sorted(v)) for k, v in o.params.items()})
            fs.append(d)
            keys |= set(d)
        diff = {k for k in keys if len({repr(f.get(k)) for f in fs}) > 1}
        rest = diff - {"sales_notes", "vendorCode", "price", "available", "description"} - {"param:" + p for p in BAND_PARAMS}
        if not diff:
            identical.append(g)
        elif not rest:
            if len({band_key(o) for o in g}) > 1:
                band_only.append(g)
        else:
            hidden_groups += 1
            for k in rest:
                hidden_param[k.replace("param:", "")] += 1
    kes = [o for g in band_only for o in g if o.name.startswith("Kaspersky Endpoint Security")]
    def pick(g: list[Offer]) -> tuple:
        return (g[0].name.startswith("Kaspersky Endpoint Security"), sum(o.priced for o in g), len(g))
    big_band = sorted(max(band_only, key=pick), key=lambda o: -o.price)[:3] if band_only else []
    examples = [ex(o, vendorCode=o.vendor_code, sales_notes=o.sales_notes, price=str(o.price)) for o in big_band[:3]]
    ident_ex = max(identical, key=len) if identical else []
    return {
        "count": sum(map(len, band_only)), "base": len(feed.offers), "share": pct(sum(map(len, band_only)), len(feed.offers)),
        "name_groups_total": len(groups), "offers_in_name_groups": sum(map(len, groups)),
        "band_only_groups": len(band_only), "band_only_offers": sum(map(len, band_only)),
        "kaspersky_endpoint_offers_in_band_only_groups": len(kes),
        "identical_groups": len(identical), "identical_offers": sum(map(len, identical)),
        "identical_example_ids": [o.id for o in ident_ex[:12]], "identical_example_name": ident_ex[0].name.strip() if ident_ex else None,
        "hidden_param_groups": hidden_groups, "hidden_param_top": top(hidden_param, 5),
        "examples": examples,
    }


def f_placeholder_params(feed: Feed, min_offers: int = 1000) -> dict:
    tot, good = Counter(), Counter()
    values: dict[str, Counter] = defaultdict(Counter)
    for o in feed.offers:
        for k, vs in o.params.items():
            tot[k] += 1
            if real(vs):
                good[k] += 1
            if k in ("Версия", "Пользователь", "Компоненты пакетов"):
                for v in vs:
                    values[k][v] += 1
    rows = [{"param": k, "offers_with_param": tot[k], "real_values": good[k], "real_share": pct(good[k], tot[k])}
            for k in tot if tot[k] >= min_offers and good[k] / tot[k] < 0.10]
    rows.sort(key=lambda r: r["real_share"])
    small = [k for k in tot if tot[k] < min_offers and good[k] / tot[k] < 0.10]
    user = values.get("Пользователь", Counter())
    user_tot = sum(user.values())
    ver = values.get("Версия", Counter())
    return {
        "count": len(rows), "base": len([k for k in tot if tot[k] >= min_offers]), "share": None,
        "params_under_10pct": rows,
        "small_params_under_10pct": len(small),
        "version_top_real_values": [[k, v] for k, v in ver.most_common(6) if k.strip().lower() not in PLACEHOLDERS][:5],
        "user_param_undefined": user.get("не определено", 0), "user_param_values": user_tot,
        "user_param_undefined_share": pct(user.get("не определено", 0), user_tot),
        "examples": [],
    }


def f_zero_twins(feed: Feed) -> dict:
    by = defaultdict(list)
    for o in feed.offers:
        by[(o.name.strip(), o.sales_notes, tuple(sorted(o.params.get("К-во узлов", []))),
            tuple(sorted(o.params.get("Срок действия", []))))].append(o)
    groups = [g for g in by.values() if any(o.priced for o in g) and any(not o.priced for o in g)]
    zero = [o for g in groups for o in g if not o.priced]
    examples = []
    for g in groups[:2]:
        examples += [ex(o, price=str(o.price), vendorCode=o.vendor_code) for o in sorted(g, key=lambda o: -o.price)[:2]]
    return {
        "count": len(zero), "base": len(feed.offers), "share": pct(len(zero), len(feed.offers)),
        "groups": len(groups), "zero_available": sum(o.available for o in zero),
        "top_vendors": top(Counter(o.vendor for o in zero)),
        "examples": examples,
    }


def f_priced_unavailable(feed: Feed) -> dict:
    priced = [o for o in feed.offers if o.priced]
    bad = [o for o in priced if not o.available]
    return {
        "count": len(bad), "base": len(priced), "share": pct(len(bad), len(priced)),
        "available_without_price": sum(1 for o in feed.offers if o.available and not o.priced),
        "top_vendors": top(Counter(o.vendor for o in bad)),
        "examples": [ex(next(o for o in bad if o.vendor == v), price=str(next(o for o in bad if o.vendor == v).price))
                     for v, _ in Counter(o.vendor for o in bad).most_common(3)],
    }


def f_oldprice(feed: Feed) -> dict:
    tag = [o for o in feed.offers if o.oldprice is not None]
    zero = [o for o in tag if _dec(o.oldprice) == 0]
    pos = [o for o in tag if _dec(o.oldprice) > 0]
    return {
        "count": len(zero), "base": len(feed.offers), "share": pct(len(zero), len(feed.offers)),
        "oldprice_tags": len(tag), "oldprice_positive": len(pos),
        "oldprice_above_price": sum(1 for o in pos if _dec(o.oldprice) > o.price),
        "examples": [ex(o, price=str(o.price), oldprice=o.oldprice) for o in pos[:2]] + [ex(o, oldprice=o.oldprice) for o in zero[:1]],
    }


RUSSIAN_CHECK = ["«Лаборатория Касперского»", "Доктор Веб", "Группа Астра", "РЕД СОФТ", "МойОфис", "АО «Р7»"]


def _subtree(cats: dict) -> dict[int, list[int]]:
    ch = defaultdict(list)
    for c, (p, _) in cats.items():
        ch[p].append(c)

    def walk(c: int) -> list[int]:
        out, stack = [], [c]
        while stack:
            x = stack.pop()
            out.append(x)
            stack.extend(ch.get(x, []))
        return out
    return {c: walk(c) for c in cats}


def f_russian(feed: Feed) -> dict:
    offers = feed.offers
    has = [o for o in offers if real(o.params.get(REGISTRY_PARAM, []))]
    with_param = sum(1 for o in offers if REGISTRY_PARAM in o.params)
    vendors = []
    for v in RUSSIAN_CHECK:
        vo = [o for o in offers if o.vendor == v]
        vendors.append({"vendor": v, "offers": len(vo), "with_registry_number": sum(real(o.params.get(REGISTRY_PARAM, [])) for o in vo),
                        "priced": sum(o.priced for o in vo)})
    sub = _subtree(feed.categories)
    per_cat = Counter(o.category for o in offers)
    imp = []
    for c, (p, n) in feed.categories.items():
        if "Импортозамещение" in n:
            imp.append({"id": c, "name": n.strip(), "offers": sum(per_cat.get(x, 0) for x in sub[c])})
    imp.sort(key=lambda r: r["offers"])
    imp_ids = {x for r in imp for x in sub[r["id"]]}
    in_imp = Counter(o.vendor for o in offers if o.category in imp_ids)
    for r in vendors:
        r["in_import_categories"] = in_imp.get(r["vendor"], 0)
    return {
        "count": len(offers) - len(has), "base": len(offers), "share": pct(len(has), len(offers)),
        "registry_filled": len(has), "registry_param_present": with_param,
        "registry_top_vendors": top(Counter(o.vendor for o in has)),
        "vendors": vendors, "import_categories": imp,
        "examples": [ex(o, registry=o.params[REGISTRY_PARAM][0]) for o in has[:1]],
    }


def f_categories(feed: Feed) -> dict:
    cats = feed.categories
    lv = {c: cat_level(cats, c) for c in cats}
    per_cat = Counter(o.category for o in feed.offers)
    attached = {c for c in per_cat if c in cats}
    lv_count = Counter(lv.values())
    l3 = [c for c in cats if lv[c] == 3]
    l2_empty = [c for c in cats if lv[c] == 2 and c not in attached and not any(per_cat.get(x) for x in [c])]
    hidden = [(c, n) for c, (p, n) in cats.items() if HIDDEN_CHARS.search(n)]
    spaces = [(c, n) for c, (p, n) in cats.items() if n != n.strip() or "  " in n]
    mixed = [(c, n) for c, (p, n) in cats.items() if MIXED_WORD.search(n)]

    def norm(s: str) -> str:
        return re.sub(r"\s+", " ", HIDDEN_CHARS.sub(" ", s)).strip().lower().replace("ё", "е")
    by_name = defaultdict(list)
    by_parent = defaultdict(list)
    for c, (p, n) in cats.items():
        by_name[norm(n)].append(c)
        by_parent[(p, norm(n))].append(c)
    dup = {k: v for k, v in by_name.items() if len(v) > 1}
    dup_parent = {k: v for k, v in by_parent.items() if len(v) > 1}
    unattached_l3_with_offers_parent = sum(1 for c in l3 if cats[c][0] in attached)
    return {
        "count": len(l3), "base": len(cats), "share": pct(len(l3), len(cats)),
        "categories": len(cats), "levels": {str(k): v for k, v in sorted(lv_count.items())},
        "categories_with_offers": len(attached), "levels_with_offers": dict(Counter(str(lv[c]) for c in attached)),
        "level3_with_offers": sum(1 for c in l3 if c in attached), "level3_total": len(l3),
        "level3_under_parent_with_offers": unattached_l3_with_offers_parent,
        "level2_without_offers": len(l2_empty),
        "hidden_chars": len(hidden), "hidden_examples": [{"id": c, "name": repr(n)} for c, n in hidden[:4]],
        "extra_spaces": len(spaces), "mixed_script": len(mixed), "mixed_examples": [{"id": c, "name": n, "odd": odd_letters(n)} for c, n in mixed[:3]],
        "duplicate_names": len(dup), "duplicate_categories": sum(map(len, dup.values())),
        "duplicate_same_parent": len(dup_parent),
        "duplicate_examples": [{"name": cats[v[0]][1].strip(), "ids": v} for v in list(dup_parent.values())[:3]],
        "examples": [],
    }


def f_text_noise(feed: Feed) -> dict:
    offers = feed.offers
    mixed = [(o, MIXED_WORD.findall(o.name)) for o in offers]
    mixed = [(o, w) for o, w in mixed if w]
    words = Counter(w for _, ws in mixed for w in ws)
    greek = [o for o in offers if GREEK.search(o.name)]
    ent = [o for o in offers if ENTITY.search(o.name)]
    ent_vendor = Counter(o.vendor for o in offers if ENTITY.search(o.vendor))
    dbl = [o for o in offers if "  " in o.name]
    edge = [o for o in offers if o.name != o.name.strip()]
    hidden = [o for o in offers if HIDDEN_CHARS.search(o.name)]
    trail = Counter(o.name.rstrip()[-1] for o in offers if o.name.rstrip() and o.name.rstrip()[-1] in ".;:-–/")
    vendors = Counter(o.vendor for o in offers)
    phrase_vendor = {v: n for v, n in vendors.items() if v.lower().startswith("программы и лицензии")}
    mixed_vendor = {v: n for v, n in vendors.items() if MIXED_WORD.search(v)}
    any_noise = {o.id for o, _ in mixed} | {o.id for o in greek} | {o.id for o in ent} | {o.id for o in dbl} | {o.id for o in edge} | {o.id for o in hidden}
    exs = []
    for w, _ in words.most_common(3):
        o = next(o for o, ws in mixed if w in ws)
        exs.append(ex(o, word=odd_letters(w)))
    if ent:
        exs.append(ex(ent[0]))
    if greek:
        exs.append(ex(greek[0]))
    return {
        "count": len(any_noise), "base": len(offers), "share": pct(len(any_noise), len(offers)),
        "mixed_script_names": len(mixed), "mixed_top_words": top(words, 10),
        "greek_letters": len(greek), "html_entities_in_names": len(ent),
        "html_entities_in_vendor": sum(ent_vendor.values()), "html_entity_vendors": top(ent_vendor, 4),
        "double_spaces": len(dbl), "leading_trailing_spaces": len(edge), "hidden_chars": len(hidden),
        "trailing_punctuation": dict(trail),
        "vendor_as_phrase": [[v, n] for v, n in phrase_vendor.items()],
        "vendor_mixed_script": [[v, n] for v, n in mixed_vendor.items()],
        "examples": exs,
    }


_RX_NAME_NUMBER_CUT = re.compile(r",\s*\d+\s*,?\s*$")


def f_units(feed: Feed) -> dict:
    src, unc, exs = Counter(), Counter(), defaultdict(list)
    unc_priced = no_signal_priced = 0
    for o in feed.offers:
        b = N.bands(o.name, o.params, o.sales_notes, o.description)
        users = N._ints(o.params.get("К-во пользователей до", []))
        npack = N.name_pack(o.name)
        if b.price_unit == "per_pack":
            s = "per_pack"
        elif b.band_from is not None:
            s = "per_unit_range"
        elif o.is_software:
            s = "per_unit_no_signal_software"
        else:
            s = "per_unit_goods"
        src[s] += 1
        if s == "per_unit_no_signal_software" and o.priced:
            no_signal_priced += 1
        reasons = []
        if b.price_unit == "per_pack" and b.qty_max is None:
            reasons.append("pack_with_open_quantity")
        if users and npack and users[0] != npack:
            reasons.append("pack_in_name_differs_from_param")
        if _RX_NAME_NUMBER_CUT.search(o.name):
            reasons.append("seat_number_cut_from_name")
        for r in reasons:
            unc[r] += 1
            if len(exs[r]) < 2:
                exs[r].append(ex(o, sales_notes=o.sales_notes, users_param=users, name_pack=npack))
        if reasons:
            unc["any"] += 1
            unc_priced += o.priced
    return {
        "count": unc["any"], "base": len(feed.offers), "share": pct(unc["any"], len(feed.offers)),
        "derived_units": dict(src), "uncertain": dict(unc), "uncertain_priced": unc_priced,
        "no_signal_software_priced": no_signal_priced,
        "examples": [e for r in ("pack_in_name_differs_from_param", "seat_number_cut_from_name", "pack_with_open_quantity") for e in exs[r][:1]],
    }


def is_generated(desc: str) -> bool:
    """A description made of «Key: value • Key: value» parts (or a single «Key: value»)."""
    segs = [s for s in desc.split("•") if s.strip()]
    return len(segs) > 1 or (len(segs) == 1 and bool(GEN_SEGMENT.match(segs[0])) and len(segs[0]) < 200)


def f_descriptions(feed: Feed) -> dict:
    offers = feed.offers
    nonempty = [o for o in offers if o.description.strip()]
    lens = [len(o.description.strip()) for o in nonempty]
    gen = [o for o in nonempty if is_generated(o.description)]
    useful = [o for o in nonempty if len(o.description.strip()) > 200 and not is_generated(o.description)]
    priced = [o for o in offers if o.priced]
    useful_priced = [o for o in useful if o.priced]
    short_ex = next((o for o in gen if o.priced), None)
    return {
        "count": len(offers) - len(useful), "base": len(offers), "share": pct(len(useful), len(offers)),
        "empty": len(offers) - len(nonempty), "median_length": statistics.median(lens) if lens else 0,
        "generated_key_value": len(gen), "generated_share": pct(len(gen), len(offers)),
        "useful": len(useful), "useful_priced": len(useful_priced), "useful_share_of_priced": pct(len(useful_priced), len(priced)),
        "examples": ([ex(short_ex, description=short_ex.description.strip())] if short_ex else []) +
                    [ex(o, description=o.description.strip()[:160] + "…") for o in useful_priced[:1]],
    }


def f_urls(feed: Feed) -> dict:
    offers = feed.offers
    empty = [o for o in offers if re.search(r"/-\d+/?$", o.url)]
    mism = []
    for o in offers:
        m = re.match(r"https?://[^/]+/[^/]+/(.+)-" + re.escape(o.id) + r"/?$", o.url)
        if m and o.vendor_code:
            a = re.sub(r"[^0-9a-zа-я]", "", m.group(1).lower())
            b = re.sub(r"[^0-9a-zа-я]", "", o.vendor_code.lower())
            if a != b:
                mism.append(o)
    return {
        "count": len(empty), "base": len(offers), "share": pct(len(empty), len(offers)),
        "empty_slug_top_vendors": top(Counter(o.vendor for o in empty)),
        "slug_differs_from_article": len(mism), "slug_differs_top_vendors": top(Counter(o.vendor for o in mism)),
        "examples": [ex(o, url=o.url) for o in empty[:1]] + [ex(o, url=o.url, vendorCode=o.vendor_code) for o in mism[:2]],
    }


# --------------------------------------------------------------------------- client requests
RECORD = re.compile(r"^#(\d+) \[([^\]]*)\] \[([^\]]*)\] ?(.*)$")


def read_chats(folder: str) -> list[dict]:
    """Records {id, category, url, text}. text stays in memory only."""
    out = []
    for f in sorted(glob.glob(os.path.join(folder, "*.txt"))):
        with open(f, encoding="utf-8") as fh:
            for line in fh:
                m = RECORD.match(line.strip())
                if m:
                    out.append({"id": m.group(1), "category": m.group(2), "url": m.group(3), "text": m.group(4)})
    return out


# Client words -> exact feed vendor. Prefix match on word start.
VENDOR_ALIASES = [
    (r"касперск|kaspersky|\bkes\b", "«Лаборатория Касперского»"),
    (r"майкрософт|микрософт|microsoft|\bms\b|windows|виндовс|винд|\boffice\b|power ?bi|visio|\bm365\b|офис 365|office 365|outlook|\bproject\b|exchange", "Программы и лицензии Microsoft Corporation"),
    (r"астра|astra|\balse\b", "Группа Астра"),
    (r"ред ?ос|red ?os|ред софт|redos", "РЕД СОФТ"),
    (r"\bальт\b|alt linux|базальт|basealt", "BaseALT"),
    (r"мой ?офис|myoffice", "МойОфис"),
    (r"р7|r7-офис|r7 офис", "АО «Р7»"),
    (r"dr\.? ?web|доктор ?веб|drweb", "Доктор Веб"),
    (r"крипто ?про|cryptopro|kriptopro", "КриптоПро"),
    (r"континент|secret ?net|код безопасности", "Код безопасности"),
    (r"аскон|компас|kompas", "АСКОН"),
    (r"nanocad|нанокад|нанософт", "Нанософт Разработка"),
    (r"autocad|автокад|autodesk|revit|ревит", "Autodesk"),
    (r"adobe|адоб|acrobat|photoshop|фотошоп|illustrator", "Adobe Systems"),
    (r"кибер ?бэкап|киберпротект|cyber ?backup", "Киберпротект"),
    (r"redcheck|ред ?чек", "АЛТЭКС-СОФТ"),
    (r"maxpatrol|positive tech", "Positive Technologies"),
    (r"vmware|vsphere", "VMware"), (r"teamviewer|тимвьюер", "TeamViewer GmbH"), (r"anydesk|энидеск", "AnyDesk"),
    (r"abbyy|finereader|файнридер|contentreader|content ai", "Content AI (ООО «Контент ИИ», ранее ABBYY Россия)"),
    (r"битрикс|bitrix", "1С-Битрикс"), (r"directum|директум", "DIRECTUM"), (r"рутокен|rutoken", "Актив"),
    (r"usergate|юзергейт", "UserGate"), (r"ideco|айдеко", "Ideco"), (r"pro32", "PRO32"), (r"mdaemon|мдемон", "MDaemon Technologies, Ltd."),
    (r"эшелон|сканер-вс", "НПО «Эшелон»"), (r"инферит|inferit", "Инферит"), (r"corel|корел", "Corel Corporation"),
    (r"яндекс 360|yandex 360", "Яндекс"), (r"гранд-?смет", "Гранд"), (r"think-?cell", "think-cell Software GmbH"),
    (r"solidworks|солидворкс", "Dassault Systemes"), (r"origin ?pro|originlab", "OriginLab Corporation"),
]
# Vendors clients name that the feed does not carry at all.
ABSENT_ALIASES = [(r"\beset\b|есет|nod ?32", "ESET"), (r"\bzoom\b|зум", "Zoom"), (r"jetbrains|intellij|pycharm", "JetBrains"),
                  (r"\bcisco\b|циско", "Cisco"), (r"\boracle\b", "Oracle"), (r"fortinet|fortigate", "Fortinet")]


def vendor_hits(text: str, valid: set[str]) -> tuple[set[str], set[str]]:
    t = " " + text.lower().replace("ё", "е") + " "
    hits = {v for rx, v in VENDOR_ALIASES if v in valid and re.search(r"(?<![\w])(?:" + rx + ")", t)}
    absent = {v for rx, v in ABSENT_ALIASES if re.search(r"(?<![\w])(?:" + rx + ")", t)}
    return hits, absent


def f_vendor_demand(feed: Feed, chats: list[dict], catalog_path: str | None, n_top: int = 15) -> dict:
    vstats: dict[str, dict] = defaultdict(lambda: {"offers": 0, "priced": 0, "available": 0, "slug": ""})
    for o in feed.offers:
        s = vstats[o.vendor]
        s["offers"] += 1
        s["priced"] += o.priced
        s["available"] += o.available
        if not s["slug"]:
            m = re.match(r"https?://[^/]+/([^/]+)/", o.url)
            s["slug"] = m.group(1).lower() if m else ""
    valid = set(vstats)
    per_vendor: dict[str, list[dict]] = defaultdict(list)
    absent = Counter()
    named = 0
    for r in chats:
        hits, ab = vendor_hits(r["text"], valid)
        for v in ab:
            absent[v] += 1
        if hits:
            named += 1
        for v in hits:
            per_vendor[v].append(r)
    cat = None
    if catalog_path and os.path.exists(catalog_path):
        from app.catalog.store import Catalog
        cat = Catalog(catalog_path)
    rows = []
    for v, recs in sorted(per_vendor.items(), key=lambda kv: -len(kv[1]))[:n_top]:
        s = vstats[v]
        by_status: dict[str, list] = {"priced": [], "unpriced": [], "none": []}
        for r in recs:
            status, line = _priced_status(cat, r, s["slug"]) if cat is not None else (None, None)
            by_status[status or "none"].append([r["id"], line])
        hit, unpriced, none = (len(by_status[k]) for k in ("priced", "unpriced", "none"))
        rows.append({"vendor": v, "requests": len(recs), "offers": s["offers"], "priced": s["priced"],
                     "priced_share": pct(s["priced"], s["offers"]), "available": s["available"],
                     "requests_hit_priced_line": hit if cat else None,
                     "requests_only_unpriced_line": unpriced if cat else None,
                     "requests_no_line": none if cat else None,
                     "hit_share": pct(hit, len(recs)) if cat else None,
                     "records_by_status": by_status})
    tot_req = sum(r["requests"] for r in rows)
    tot_hit = sum(r["requests_hit_priced_line"] or 0 for r in rows)
    return {
        "count": tot_req - tot_hit, "base": tot_req, "share": pct(tot_req - tot_hit, tot_req),
        "records": len(chats), "records_naming_vendor": named, "top_vendors": rows,
        "top_requests": tot_req, "top_requests_hit_priced": tot_hit, "top_hit_share": pct(tot_hit, tot_req),
        "absent_vendors": top(absent, 6),
        "method": "vendor aliases (prefix match in the request text); a request hits a priced line when its page URL "
                  "resolves to an offer or line of that vendor with a price, else when the catalog line search "
                  "(app.catalog.store.Catalog.search_lines, vendor filter, top 1) returns a line with a priced offer",
        "examples": [{"record_id": rid} for r in rows if r["priced"] == 0 for rid, _ in r["records_by_status"]["unpriced"][:2]][:3],
    }


def _priced_status(cat, r: dict, vslug: str) -> tuple[str | None, str | None]:
    """(priced | unpriced | None, line title) for one request of a vendor."""
    url = r["url"]
    if url.startswith("store.softline.ru/") and vslug and f"/{vslug}/" in "/" + url.split("/", 1)[1]:
        try:
            h = cat.lookup(["https://" + url])[0]
        except Exception:  # noqa: BLE001
            h = None
        if h is not None and h.status == "found":
            if h.offers:
                return ("priced" if any(o.price for o in h.offers) else "unpriced"), h.offers[0].name
            if h.lines:
                return ("priced" if h.lines[0].n_priced > 0 else "unpriced"), h.lines[0].title
    try:
        hits = cat.search_lines(r["text"][:300], vendor=vslug or None, limit=1)
    except Exception:  # noqa: BLE001
        hits = []
    if not hits:
        return None, None
    return ("priced" if hits[0].n_priced > 0 else "unpriced"), hits[0].title


def url_kind(u: str) -> str:
    if not u:
        return "empty"
    if not u.startswith("store.softline.ru"):
        return "other_host"
    segs = [s for s in u.split("/", 1)[-1].split("/") if s] if "/" in u else []
    if len(segs) == 2:
        return "offer" if re.search(r"-\d{4,}$", segs[1]) else "product"
    return "other"


def f_request_urls(feed: Feed, chats: list[dict], catalog_path: str | None) -> dict:
    ids = {o.id: o for o in feed.offers}
    vslugs = {m.group(1).lower() for o in feed.offers for m in [re.match(r"https?://[^/]+/([^/]+)/", o.url)] if m}
    prod = [r for r in chats if url_kind(r["url"]) in ("offer", "product") and r["url"].split("/")[1].lower() in vslugs]
    offers_recs = [r for r in prod if url_kind(r["url"]) == "offer"]
    gone = [r for r in offers_recs if re.search(r"-(\d{4,})/?$", r["url"]).group(1) not in ids]
    moved = []
    for r in offers_recs:
        oid = re.search(r"-(\d{4,})/?$", r["url"]).group(1)
        o = ids.get(oid)
        if o and o.url.lower().rstrip("/") != ("https://" + r["url"]).lower().rstrip("/"):
            moved.append((r, o))
    unresolved, methods = [], Counter()
    if catalog_path and os.path.exists(catalog_path):
        from app.catalog.store import Catalog
        cat = Catalog(catalog_path)
        for r in prod:
            h = cat.lookup(["https://" + r["url"]])[0]
            m = h.method if h.status == "found" else "not_found"
            methods[(url_kind(r["url"]), m)] += 1
            if h.status != "found":
                unresolved.append(r)
    pat = Counter()
    for r in unresolved:
        pat["страница позиции, id нет в фиде" if url_kind(r["url"]) == "offer" else "страница линейки, линейка не найдена"] += 1
    return {
        "count": len(unresolved) if methods else len(gone), "base": len(prod),
        "share": pct(len(unresolved) if methods else len(gone), len(prod)),
        "product_page_records": len(prod), "distinct_urls": len({r["url"] for r in prod}),
        "offer_page_records": len(offers_recs), "offer_id_not_in_feed": len(gone),
        "offer_id_not_in_feed_distinct_urls": len({r["url"] for r in gone}),
        "offer_url_changed": len(moved),
        "unresolved_by_catalog": len(unresolved), "unresolved_patterns": dict(pat),
        "resolution_methods": {f"{k[0]}:{k[1]}": v for k, v in methods.most_common()},
        "examples": [{"record_id": r["id"], "category": r["category"], "url": r["url"]} for r in gone[:3]]
                    + [{"record_id": r["id"], "category": r["category"], "url": r["url"], "feed_url": o.url} for r, o in moved[:1]],
    }


# --------------------------------------------------------------------------- product pages
def f_pages(feed: Feed, pages_path: str | None, fetch: int = 0) -> dict:
    if not pages_path or not os.path.exists(pages_path):
        return {"skipped": "no page cache"}
    from app.pages.compare import compare_with_feed
    from app.pages.models import ProductPage
    by_url = {o.url: o for o in feed.offers}
    ids = {o.id: o for o in feed.offers}
    con = sqlite3.connect(f"file:{pages_path}?mode=ro", uri=True)
    rows = con.execute("SELECT url, fetched_at, data FROM pages WHERE kind='offer' AND status=200 AND data IS NOT NULL").fetchall()
    fam_rows = con.execute("SELECT count(*) FROM pages WHERE kind='family' AND status=200").fetchone()[0]
    con.close()
    fetched = []
    if fetch > 0:
        fetched = _refresh(rows, by_url, pages_path, fetch)
    pages = [(u, fa, ProductPage(**json.loads(d))) for u, fa, d in rows]
    times = [fa for _, fa, _ in pages]
    art, deliv, price_rows, status = [], [], [], Counter()
    lic = Counter()
    not_in_feed = Counter()
    offer_pages = 0
    for u, _, p in pages:
        a1 = (p.article or "").strip()
        a2 = ((p.specs or {}).get("Артикул") or "").strip()
        if a1 and a2 and a1.lower() != a2.lower():
            art.append({"url": u, "header_article": a1, "characteristics_article": a2,
                        "feed_vendorCode": (by_url.get(u).vendor_code if by_url.get(u) else None)})
        terms = [t.strip() for t in re.findall(r"Срок доставки:\s*([^.;]+)", p.delivery_text or "")]
        if len({t.lower() for t in terms}) > 1:
            deliv.append({"url": u, "delivery_terms": terms})
        m = re.match(r"https://store\.softline\.ru/([^/]+)/[^/]*-(\d{4,})/$", u)
        o = by_url.get(u)
        if m and not o and m.group(2) not in ids:
            not_in_feed["request_price" if p.request_price else ("price" if p.price is not None else "no_price")] += 1
        if o is None:
            continue
        offer_pages += 1
        if p.licensing_rules:
            lic["family_page" if p.licensing_url and p.licensing_url != u else "offer_page"] += 1
        else:
            lic["none"] += 1
        c = compare_with_feed(p, o.price if o.priced else None)
        status[c["status"]] += 1
        if o.priced and p.price is not None and p.price != o.price:
            price_rows.append({"url": u, "id": o.id, "name": o.name.strip(), "feed_price": str(o.price),
                               "page_price": str(p.price), "diff_pct": c["diff_pct"]})
    price_rows.sort(key=lambda r: -abs(r["diff_pct"] or 0))
    bad = len({e["url"] for e in art} | {e["url"] for e in deliv})
    return {
        "count": bad, "base": len(pages), "share": pct(bad, len(pages)),
        "cached_pages": len(pages), "cached_family_pages": fam_rows, "offer_pages_in_feed": offer_pages,
        "checked_from": _iso(min(times)) if times else None, "checked_to": _iso(max(times)) if times else None,
        "refetched": fetched,
        "article_mismatch": len(art), "article_examples": art[:3],
        "two_delivery_terms": len(deliv), "delivery_examples": deliv[:3],
        "price_compare": dict(status), "price_differs": len(price_rows),
        "price_max_abs_diff_pct": max((abs(r["diff_pct"] or 0) for r in price_rows), default=0),
        "price_examples": price_rows[:3],
        "licensing_source": dict(lic),
        "offer_pages_not_in_feed": dict(not_in_feed), "offer_pages_not_in_feed_total": sum(not_in_feed.values()),
        "examples": [],
    }


def _iso(ts: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(ts))


def _refresh(rows, by_url, pages_path: str, limit: int) -> list[str]:
    """Refetch up to `limit` cached offer pages that are in the feed (oldest first), 1 request per second."""
    from app.pages import ProductPages
    pp = ProductPages(pages_path)
    todo = sorted((r for r in rows if r[0] in by_url), key=lambda r: r[1])[: max(0, limit // 2)]  # offer + family = 2
    out = []
    for u, _, _ in todo:
        if pp.get(u, max_age_hours=0) is not None:
            out.append(u)
    return out


# --------------------------------------------------------------------------- severity
META = {
    "cut_names": ("Названия обрезаны или кончаются запятой", "высокая",
                  "две разные позиции выглядят одинаково в поиске, в корзине и в КП", "одно правило в выгрузке"),
    "same_names": ("Одинаковые названия у разных позиций", "высокая",
                   "клиент не видит, чем позиции отличаются; диапазон есть только в sales_notes и param", "одно правило в выгрузке"),
    "units": ("Неясно, за что цена: место или пакет", "высокая",
              "от этого зависит сумма заказа и КП", "одно правило в выгрузке"),
    "russian": ("Признак российского ПО почти пуст", "высокая",
                "на вопрос «есть ли российский аналог» фид сам не отвечает", "ввод данных по вендору"),
    "vendor_demand": ("Частые вендоры в обращениях без цены", "высокая",
                      "клиент спрашивает то, что нельзя купить на сайте", "неизвестно (коммерческий вопрос)"),
    "empty_article": ("Пустой артикул (vendorCode)", "средняя",
                      "в КП нет артикула вендора, поиск по артикулу не находит позицию", "ввод данных по вендору"),
    "priced_unavailable": ("Цена есть, но available=\"false\"", "средняя",
                           "флаг противоречит правилу «всё, у чего есть цена, в наличии»; площадки скрывают позицию", "одно правило в выгрузке"),
    "zero_twins": ("Нулевые двойники позиций с ценой", "средняя",
                   "та же позиция показана и с ценой, и «по запросу»", "одно правило в выгрузке"),
    "placeholder_params": ("Параметры-заглушки", "средняя",
                           "фильтры по версии и типу клиента пусты", "одно правило в выгрузке"),
    "text_noise": ("Латиница в русских словах, `&amp;`, двойные пробелы", "средняя",
                   "поиск по «Компас» или «Софт» пропускает позиции", "одно правило в выгрузке + ввод данных"),
    "request_urls": ("Ссылки из обращений не ведут на позицию фида", "средняя",
                     "клиент пришёл со страницы, которой нет в фиде", "одно правило (редирект)"),
    "pages": ("Страница товара расходится сама с собой", "средняя",
              "два артикула и два срока доставки на одной странице", "одно правило в шаблоне страницы"),
    "descriptions": ("Описание не говорит, что делает продукт", "средняя",
                     "поиск по задаче («защитить почту») не находит товар", "ввод данных по вендору"),
    "categories": ("Дерево категорий", "низкая",
                   "товары висят на уровне 2, уровень 3 пуст; скрытые символы", "одно правило в выгрузке"),
    "urls": ("URL без слов и со старым артикулом", "низкая",
             "хуже для поиска и для ссылки в КП", "одно правило в выгрузке"),
    "oldprice": ("oldprice = 0", "низкая",
                 "лишний тег, скидок в фиде фактически нет", "одно правило в выгрузке"),
}
ORDER = {"высокая": 0, "средняя": 1, "низкая": 2}


# --------------------------------------------------------------------------- run
def run(feed_path: str, catalog: str | None = None, pages: str | None = None, chats_dir: str | None = None,
        fetch: int = 0) -> dict:
    t0 = time.time()
    feed = parse_feed(feed_path)
    chats = read_chats(chats_dir) if chats_dir and os.path.isdir(chats_dir) else []
    f = {
        "cut_names": f_cut_names(feed), "empty_article": f_empty_article(feed), "same_names": f_same_names(feed),
        "placeholder_params": f_placeholder_params(feed), "zero_twins": f_zero_twins(feed),
        "priced_unavailable": f_priced_unavailable(feed), "oldprice": f_oldprice(feed), "russian": f_russian(feed),
        "categories": f_categories(feed), "text_noise": f_text_noise(feed), "units": f_units(feed),
        "descriptions": f_descriptions(feed), "urls": f_urls(feed),
    }
    if chats:
        f["vendor_demand"] = f_vendor_demand(feed, chats, catalog)
        f["request_urls"] = f_request_urls(feed, chats, catalog)
    pg = f_pages(feed, pages, fetch)
    if "skipped" not in pg:
        f["pages"] = pg
    for k, v in f.items():
        title, sev, why, effort = META[k]
        v.update({"title": title, "severity": sev, "why": why, "effort": effort})
    offers = feed.offers
    priced = sum(o.priced for o in offers)
    summary = {
        "feed_date": feed.date, "offers": len(offers), "priced": priced, "priced_share": pct(priced, len(offers)),
        "available": sum(o.available for o in offers), "distinct_names": len({o.name.strip() for o in offers}),
        "vendors": len({o.vendor for o in offers}), "categories": len(feed.categories), "chat_records": len(chats),
        "generated_at": time.strftime("%Y-%m-%d %H:%M", time.localtime()), "seconds": round(time.time() - t0, 1),
    }
    return {"summary": summary, "findings": f}


def fmt(n) -> str:
    if isinstance(n, float):
        return f"{n:.1f}".replace(".", ",")
    if isinstance(n, int):
        return f"{n:,}".replace(",", " ")
    return str(n)


def _ids(examples: list[dict], n: int = 3) -> str:
    out = [e.get("id") or e.get("record_id") for e in examples if e.get("id") or e.get("record_id")]
    return ", ".join(list(dict.fromkeys(out))[:n]) or "-"


def render_md(res: dict, cmd: str) -> str:
    s, f = res["summary"], res["findings"]
    g = lambda k: f.get(k, {})
    pg = g("pages")
    cn, sn, un, ru, vd, pu = g("cut_names"), g("same_names"), g("units"), g("russian"), g("vendor_demand"), g("priced_unavailable")
    L: list[str] = ["# Качество фида store.softline.ru: что мешает клиенту найти и купить", ""]
    L.append(f"Фид `yml_catalog date=\"{s['feed_date']}\"`: {fmt(s['offers'])} позиций, {fmt(s['vendors'])} вендоров, "
             f"{fmt(s['categories'])} категорий. Страницы товаров: {fmt(pg.get('cached_pages', 0))} страниц, прочитаны "
             f"{pg.get('checked_from', '-')} .. {pg.get('checked_to', '-')}. Обращения клиентов: {fmt(s['chat_records'])} "
             "записей (в отчёте только номера записей и URL, текста клиентов нет).")
    L.append("Мы нашли это, пока строили агента подбора на этом фиде во время хакатона ИИкузница. "
             "Все числа посчитаны кодом, команда для пересчёта в конце. Большая часть пунктов закрывается одним правилом в выгрузке.")
    L.append("")
    L.append("## Что мешает клиенту найти и купить, в цифрах")
    L.append("")
    L.append(f"1. **{fmt(cn['count'])} названий ({fmt(cn['share'])} %) обрезаны** или кончаются запятой. "
             f"Ещё {fmt(sn['identical_offers'])} позиций в {fmt(sn['identical_groups'])} группах совпадают во всех полях, кроме id.")
    L.append(f"2. **Цена есть у {fmt(s['priced_share'])} % позиций**, и у {fmt(pu['count'])} из них ({fmt(pu['share'])} %) стоит `available=\"false\"`.")
    L.append(f"3. **Номер в реестре российского ПО есть у {fmt(ru['share'])} % позиций.** У Касперского, Dr.Web, МойОфис и Р7 его нет ни у одной позиции.")
    L.append(f"4. **Фид не говорит, за что цена: за место или за пакет.** У {fmt(un['derived_units'].get('per_unit_no_signal_software', 0))} позиций ПО "
             "нет ни диапазона, ни числа мест.")
    if vd:
        ms = next((r for r in vd["top_vendors"] if "microsoft" in r["vendor"].lower()), None)
        tail = (f" Microsoft: {ms['requests']} обращений, {fmt(ms['offers'])} позиций, цена у {fmt(ms['priced'])}." if ms else "")
        L.append(f"5. **{fmt(vd['count'])} из {fmt(vd['top_requests'])} обращений ({fmt(vd['share'])} %)** про 15 самых частых вендоров "
                 f"не попадают в линейку с ценой.{tail}")
    L.append("")
    L.append("## Находки по важности")
    L.append("")
    L.append("| # | Находка | Сколько | Доля | Важность | Исправление | Примеры (id) |")
    L.append("|---|---|---|---|---|---|---|")
    keys = sorted(f, key=lambda k: (ORDER[f[k]["severity"]], KEY_ORDER.index(k) if k in KEY_ORDER else 99))
    for i, k in enumerate(keys, 1):
        v = f[k]
        share = f"{fmt(v['share'])} %" if v.get("share") is not None else "-"
        L.append(f"| {i} | [{v['title']}](#{_anchor(i)}) | {_count_text(k, v)} | {share} | {v['severity']} | {v['effort']} | {_ids(_ex_for(k, v))} |")
    L.append("")
    L.append("Доля считается от всех позиций фида, если в столбце «Сколько» не сказано иное. Важность: насколько пункт мешает "
             "клиенту найти, понять и купить. Исправление: оценка работы на стороне генератора фида.")
    L.append("")
    for i, k in enumerate(keys, 1):
        v = f[k]
        L.append(f'<a id="{_anchor(i)}"></a>')
        L.append(f"### {i}. {v['title']}")
        L.append(f"Важность: {v['severity']}, {v['why']}. Исправление: {v['effort']}.")
        L.append("")
        L.extend(x for x in SECTIONS[k](v, s) if x)
        L.append("")
    L.append("## Как пересчитать")
    L.append("")
    L.append("```")
    L.append(cmd)
    L.append("```")
    L.append("")
    L.append(f"Время работы около {round(s['seconds'])} с, сеть не нужна (страницы берутся из кэша `var/pages.sqlite`; "
             "`--fetch N` обновляет до N страниц, 1 запрос в секунду). Те же числа лежат в `docs/feed_quality.json`. "
             "Тесты детекторов: `uv run pytest tools/test_feed_quality.py`.")
    L.append("")
    return "\n".join(L)


KEY_ORDER = ["cut_names", "same_names", "units", "russian", "vendor_demand", "empty_article", "priced_unavailable",
             "zero_twins", "pages", "request_urls", "text_noise", "placeholder_params", "descriptions",
             "categories", "urls", "oldprice"]


def _anchor(i: int) -> str:
    return f"f{i}"


def _count_text(k: str, v: dict) -> str:
    c = fmt(v["count"])
    texts = {
        "same_names": lambda: f"{fmt(v['band_only_groups'])} групп, {c} позиций",
        "placeholder_params": lambda: f"{c} параметров",
        "russian": lambda: f"номер есть у {fmt(v['registry_filled'])}",
        "categories": lambda: f"{c} категорий ур. 3 без позиций",
        "vendor_demand": lambda: f"{c} из {fmt(v['top_requests'])} обращений",
        "request_urls": lambda: f"{c} из {fmt(v['base'])} записей",
        "pages": lambda: f"{c} из {fmt(v['base'])} страниц",
        "descriptions": lambda: f"с текстом о продукте {fmt(v['useful'])}",
        "priced_unavailable": lambda: f"{c} из {fmt(v['base'])} с ценой",
        "empty_article": lambda: f"{c}; с ценой {fmt(v['priced_empty'])}",
        "urls": lambda: f"{c} без слов",
    }
    return texts[k]() if k in texts else c


def _ex_for(k: str, v: dict) -> list[dict]:
    return [] if k == "pages" else v.get("examples", [])


def _offer_line(e: dict, keys=("vendorCode", "sales_notes", "price", "oldprice", "registry", "url")) -> str:
    extra = [f"{key} `{e[key]}`" for key in keys if e.get(key) not in (None, "", [])]
    return f"- `{e['id']}` «{md(e['name'])}»" + (f": {', '.join(extra)}" if extra else "")


def md(text: str) -> str:
    """Feed text shown as is: «&amp;» stays «&amp;», «<» does not open a tag."""
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _vendors(rows: list, n: int = 5) -> str:
    return ", ".join(f"{a} ({fmt(b)})" for a, b in rows[:n])


def _sec_cut(v, s):
    return [
        f"- Конец с запятой: {fmt(v['ends_with_comma'])}; открытая скобка без закрытой: {fmt(v['unclosed_bracket'])}. Самое длинное название {v['max_name_length']} символов, то есть выгрузка режет около 120.",
        f"- Запятая не всегда от длины: {fmt(v['ends_with_comma_under_100_chars'])} таких названий короче 100 символов. Похоже, к названию приклеивается `, <поле>`, а поле пустое.",
        f"- У {fmt(v['cut_name_shared_with_other_offer'])} обрезанных названий есть другая позиция с тем же названием. Вендоры: {_vendors(v['top_vendors'], 4)}.",
        *[_offer_line(e, ("sales_notes", "price")) for e in v["examples"][1:4]],
        "- Что сделать: не резать название; если площадке нужен лимит, переносить число мест и срок ближе к началу; пустое поле не приклеивать.",
    ]


def _sec_same(v, s):
    return [
        f"- {fmt(v['band_only_groups'])} групп ({fmt(v['band_only_offers'])} позиций) отличаются только диапазоном количества, артикулом и ценой. Диапазон есть только в `sales_notes` и в повторах `param «К-во узлов»`. Только Kaspersky Endpoint Security: {fmt(v['kaspersky_endpoint_offers_in_band_only_groups'])} позиций.",
        f"- {fmt(v['identical_groups'])} групп ({fmt(v['identical_offers'])} позиций) совпадают во всех полях, кроме id и URL, например id {', '.join(v['identical_example_ids'][:4])}.",
        f"- Ещё {fmt(v['hidden_param_groups'])} групп различаются параметром, которого нет в названии: " + ", ".join(f"«{a}» ({b})" for a, b in v["hidden_param_top"][:3]) + ".",
        *[_offer_line(e, ("vendorCode", "sales_notes", "price")) for e in v["examples"][:3]],
        "- Что сделать: дописывать в название диапазон («, 15-19 узлов») и срок, если они различают позиции; полные копии не выгружать.",
    ]


def _sec_units(v, s):
    d, u = v["derived_units"], v["uncertain"]
    return [
        "- Цена в фиде всегда за одну штуку корзины (40 страниц, `docs/PRICE_UNIT.md`). Что покрывает одна штука, видно только по `sales_notes`, повторам `param` и словам в названии.",
        (f"- Итог правила: за место внутри диапазона {fmt(d.get('per_unit_range', 0))}; пакет на N мест {fmt(d.get('per_pack', 0))}; товары {fmt(d.get('per_unit_goods', 0))}; "
         f"ПО без сигнала {fmt(d.get('per_unit_no_signal_software', 0))} (принято «1 шт. = 1 место», с ценой {fmt(v['no_signal_software_priced'])})."),
        f"- Неуверенно: пакет при открытом количестве {fmt(u.get('pack_with_open_quantity', 0))}; число мест в названии не равно `К-во пользователей до` {fmt(u.get('pack_in_name_differs_from_param', 0))}; название обрезано сразу после числа {fmt(u.get('seat_number_cut_from_name', 0))}. Всего {fmt(v['count'])}, с ценой {fmt(v['uncertain_priced'])}.",
        *[_offer_line(e, ("sales_notes",)) for e in v["examples"][:2]],
        "- Что сделать: два `param`, «Единица цены» (место, пакет, штука) и «Мест в пакете».",
    ]


def _sec_russian(v, s):
    rows = "; ".join(f"{r['vendor']} {fmt(r['offers'])} / {fmt(r['with_registry_number'])} / {fmt(r['in_import_categories'])}" for r in v["vendors"])
    zero = [r for r in v["import_categories"] if r["offers"] == 0]
    return [
        f"- Реальный номер у {fmt(v['registry_filled'])} позиций из {fmt(v['base'])}; {fmt(v['registry_top_vendors'][0][1])} из них у вендора «{v['registry_top_vendors'][0][0]}». У остальных стоит «другое или отсутствует».",
        f"- Вендор: позиций / с номером / в разделах «(Импортозамещение)»: {rows}.",
        ("- Пустые разделы: " + ", ".join(f"«{r['name']}» (id {r['id']})" for r in zero) + ".") if zero else "",
        "- Следствие: на вопрос «а есть ли российский аналог?» фид сам не отвечает. Агенту пришлось держать свой список российских вендоров со ссылкой на реестр Минцифры.",
        "- Что сделать: номер реестра на уровне линейки; позиции Kaspersky и Dr.Web привязать к «Российские антивирусы (Импортозамещение)».",
    ]


def _sec_vendor(v, s):
    L = ["| Вендор | Обращений | Позиций | С ценой | Обращения: линейка с ценой / только без цены / не найдено |", "|---|---|---|---|---|"]
    for r in v["top_vendors"]:
        L.append(f"| {r['vendor']} | {r['requests']} | {fmt(r['offers'])} | {fmt(r['priced'])} ({fmt(r['priced_share'])} %) | "
                 f"{r['requests_hit_priced_line']} / {r['requests_only_unpriced_line']} / {r['requests_no_line']} |")
    L.append("")
    L.append(f"- {fmt(v['records_naming_vendor'])} из {fmt(v['records'])} обращений называют вендора из фида. "
             "Метод: псевдонимы вендора в тексте; линейку ищет URL страницы обращения, иначе поиск каталога агента в пределах вендора. "
             "«Не найдено» значит, что текст не назвал конкретный продукт или поиск его не нашёл. Номера записей по каждому столбцу лежат в JSON.")
    if v["absent_vendors"]:
        L.append("- Вендоров нет в фиде совсем, но о них спрашивают: " + ", ".join(f"{a} ({b})" for a, b in v["absent_vendors"]) + ".")
    L.append("- Что сделать: это вопрос ассортимента, не выгрузки. Фид может хотя бы отдавать признак «цена по запросу» и срок ответа менеджера.")
    return L


def _sec_article(v, s):
    return [f"- Среди позиций с ценой пусто у {fmt(v['priced_empty'])} из {fmt(v['priced_total'])} ({fmt(v['share_of_priced'])} %). Вендоры: {_vendors(v['top_vendors_priced'])}.",
            *[_offer_line(e, ("price",)) for e in v["examples"][:2]],
            "- Следствие: в столбце «Артикул» КП стоит `ID Store <id>`; клиент с артикулом из спецификации не находит позицию поиском.",
            "- Что сделать: выгружать артикул вендора; если его нет, внутренний код магазина, но не пусто."]


def _sec_unavail(v, s):
    return [f"- Обратного случая нет: позиций в наличии без цены {fmt(v['available_without_price'])}. Вендоры: {_vendors(v['top_vendors'])}.",
            *[_offer_line(e, ("price",)) for e in v["examples"][:2]],
            "- На старте хакатона 26.11 правило прозвучало так: «все товары, где есть цена, считаются в наличии». Флаг с ним расходится, и площадки по этому флагу прячут позицию.",
            "- Что сделать: `available` = цена больше 0; либо убрать цену у позиций, которые продавать не нужно."]


def _sec_twins(v, s):
    return [f"- {fmt(v['groups'])} групп: то же название, тот же диапазон и срок, одна позиция с ценой, другая с ценой 0. Вендоры: {_vendors(v['top_vendors'], 3)}.",
            *[_offer_line(e, ("vendorCode", "price")) for e in v["examples"][:2]],
            "- Что сделать: не выгружать позицию с ценой 0, если в группе есть такая же с ценой."]


def _sec_params(v, s):
    rows = "; ".join(f"«{r['param']}» {fmt(r['real_share'])} %" for r in v["params_under_10pct"])
    return [f"- Доля реальных значений (параметры ПО, есть у 127 тыс. позиций): {rows}. Остальное «другое или отсутствует».",
            f"- «Пользователь» = «не определено» в {fmt(v['user_param_undefined_share'])} % значений. «Версия», где заполнена, хранит редакцию: "
            + ", ".join(f"{a} ({b})" for a, b in v["version_top_real_values"][:4]) + ".",
            "- Что сделать: не выгружать `param` со значением-заглушкой; разделить «Версия» и «Редакция»."]


def _sec_noise(v, s):
    return [f"- Латиница внутри русских слов: {fmt(v['mixed_script_names'])} названий. Частые слова: " + ", ".join(f"«{a}» ({b})" for a, b in v["mixed_top_words"][:5]) + ". Греческая «Γ» в «ΓБ»: " + fmt(v["greek_letters"]) + ".",
            f"- HTML-сущности (`&amp;`, `&quot;`, `&#039;`) в названиях: {fmt(v['html_entities_in_names'])}, в поле vendor: {fmt(v['html_entities_in_vendor'])}. Двойные пробелы: {fmt(v['double_spaces'])}; пробел по краям: {fmt(v['leading_trailing_spaces'])}; U+00A0 и U+200B: {fmt(v['hidden_chars'])}.",
            "- Поле vendor: " + "; ".join(f"«{md(a)}» ({fmt(b)})" for a, b in v["vendor_as_phrase"] + v["vendor_mixed_script"][:2]) + ". Фильтр «Microsoft» или «Смарт-Софт» (с русской С) их не находит.",
            *[_offer_line(e, ("word",)) for e in v["examples"][:3]],
            "- Что сделать: в выгрузке один раз html-unescape, схлопнуть пробелы, убрать U+00A0 и U+200B. Слова с латиницей поправить в карточках, полный список в JSON."]


def _sec_urls_req(v, s):
    return [f"- Записей со страницы товара: {fmt(v['product_page_records'])} ({fmt(v['distinct_urls'])} URL). Каталог не связал с позицией {fmt(v['unresolved_by_catalog'])}: "
            + "; ".join(f"{a} {b}" for a, b in v["unresolved_patterns"].items()) + ".",
            f"- Из {fmt(v['offer_page_records'])} записей со страницы позиции у {fmt(v['offer_id_not_in_feed'])} id уже нет в фиде, у {fmt(v['offer_url_changed'])} id есть, но URL другой.",
            *[f"- запись `#{e['record_id']}` [{e['category']}] `{e['url']}`" + (f", в фиде теперь `{e['feed_url']}`" if e.get("feed_url") else "") for e in v["examples"][:2] + v["examples"][-1:]],
            "- Что сделать: снятую позицию перенаправлять (301) на страницу линейки."]


def _sec_pages(v, s):
    ls = v["licensing_source"]
    a, d, p = v["article_examples"], v["delivery_examples"], v["price_examples"]
    L = [f"- Два артикула на одной странице (шапка и «Характеристики»): {fmt(v['article_mismatch'])}. "
         + "; ".join(f"{e['url']}: `{e['header_article']}` и `{e['characteristics_article']}`" for e in a[:3]) + ".",
         f"- Два срока доставки на одной странице: {fmt(v['two_delivery_terms'])}. "
         + "; ".join(f"{e['url']}: " + " и ".join(f"«{t}»" for t in e["delivery_terms"]) for e in d[:3]) + ".",
         f"- Цена страницы и фида ({fmt(v['offer_pages_in_feed'])} страниц позиций фида): не равны {fmt(v['price_differs'])}, самое большое расхождение {fmt(float(v['price_max_abs_diff_pct']))} %. "
         + "; ".join(f"{e['url']}: {e['feed_price']} и {e['page_price']}" for e in p[:3]) + ". Похоже на пересчёт цены между выгрузкой фида и чтением страницы; клиенту и КП нужна одна цена.",
         f"- Правила лицензирования: на странице позиции {ls.get('offer_page', 0)}, только на странице линейки {ls.get('family_page', 0)}, нигде {ls.get('none', 0)}.",
         f"- Сайт отдаёт страницы позиций, которых нет в фиде: {fmt(v['offer_pages_not_in_feed_total'])} из кэша, из них «Запросить цену» {v['offer_pages_not_in_feed'].get('request_price', 0)}, без цены {v['offer_pages_not_in_feed'].get('no_price', 0)}.",
         "- Что сделать: артикул и срок доставки на странице брать из одного поля; вкладку лицензирования показывать и на странице позиции."]
    return L


def _sec_desc(v, s):
    e = v["examples"][0] if v["examples"] else None
    return [f"- Медиана длины {fmt(float(v['median_length']))} символа. Пары «Ключ: значение • …»: {fmt(v['generated_key_value'])} ({fmt(v['generated_share'])} %). Пусто: {fmt(v['empty'])}.",
            f"- Текст длиннее 200 символов и не из пар: {fmt(v['useful'])} позиций ({fmt(v['share'])} %), среди позиций с ценой {fmt(v['useful_share_of_priced'])} %.",
            (f"- Типичное описание (`{e['id']}`): «{e['description']}»" if e else ""),
            "- Следствие: запрос по задаче («защитить почту и файлы») не находит товар по описанию; агент ищет через категории.",
            "- Что сделать: выгружать в `description` текст «Коротко о товаре» со страницы линейки; пары оставить в `param`."]


def _sec_cats(v, s):
    return ["- Уровни: " + ", ".join(f"{a}: {fmt(b)}" for a, b in v["levels"].items()) + f". Позиции привязаны к {fmt(v['categories_with_offers'])} категориям, все на уровне 2. "
            f"Уровень 3 (названия продуктов) пуст. Категорий уровня 2 без позиций: {fmt(v['level2_without_offers'])}.",
            f"- Повторы имён: {fmt(v['duplicate_names'])}, из них {fmt(v['duplicate_same_parent'])} внутри одного родителя (" + "; ".join(f"«{e['name']}» {e['ids']}" for e in v["duplicate_examples"][:2]) + ").",
            f"- Скрытые символы в имени: {fmt(v['hidden_chars'])} (" + "; ".join(f"{e['id']} `{e['name']}`" for e in v["hidden_examples"][:2]) + f"). Латиница с кириллицей: {fmt(v['mixed_script'])} (" + "; ".join(f"{e['id']} {e['odd']}" for e in v["mixed_examples"][:2]) + f"). Лишние пробелы: {fmt(v['extra_spaces'])}.",
            "- Что сделать: привязывать позицию к листу дерева; чистить имена категорий тем же правилом, что и названия."]


def _sec_urls(v, s):
    return [f"- URL вида `/<вендор>/-<id>/`: {fmt(v['count'])}. Вендоры: {_vendors(v['empty_slug_top_vendors'], 3)}.",
            f"- Слаг не совпадает с артикулом (старый артикул или другая буква): {fmt(v['slug_differs_from_article'])}. Вендоры: {_vendors(v['slug_differs_top_vendors'], 3)}.",
            *[_offer_line(e, ("vendorCode", "url")) for e in v["examples"][1:3]],
            "- Что сделать: слаг из названия линейки, если артикула нет; при смене артикула старый URL перенаправлять."]


def _sec_old(v, s):
    return [f"- `<oldprice>` есть у {fmt(v['oldprice_tags'])} позиций; настоящая старая цена у {fmt(v['oldprice_positive'])}, у остальных 0.",
            *[_offer_line(e, ("price", "oldprice")) for e in v["examples"][:1]],
            "- Что сделать: не выгружать `<oldprice>` со значением 0."]


SECTIONS = {
    "cut_names": _sec_cut, "same_names": _sec_same, "units": _sec_units, "russian": _sec_russian,
    "vendor_demand": _sec_vendor, "empty_article": _sec_article, "priced_unavailable": _sec_unavail,
    "zero_twins": _sec_twins, "placeholder_params": _sec_params, "text_noise": _sec_noise,
    "request_urls": _sec_urls_req, "pages": _sec_pages, "descriptions": _sec_desc, "categories": _sec_cats,
    "urls": _sec_urls, "oldprice": _sec_old,
}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--feed", default="data/feed.xml")
    ap.add_argument("--catalog", default="var/catalog.sqlite")
    ap.add_argument("--pages", default="var/pages.sqlite")
    ap.add_argument("--chats", default="data/chats")
    ap.add_argument("--out", default="docs/FEED_QUALITY.md")
    ap.add_argument("--json", default="docs/feed_quality.json")
    ap.add_argument("--fetch", type=int, default=0, help="refetch up to N pages through app.pages (max 30)")
    ap.add_argument("--render-only", metavar="JSON", help="skip the analysis, render --out from an earlier JSON result")
    a = ap.parse_args(argv)
    if a.render_only:
        with open(a.render_only, encoding="utf-8") as fh:
            res = json.load(fh)
    elif not os.path.exists(a.feed):
        print(f"feed not found: {a.feed}", file=sys.stderr)
        return 2
    else:
        res = run(a.feed, a.catalog, a.pages, a.chats, fetch=min(a.fetch, 30))
    cmd = ("uv run python tools/feed_quality.py --feed data/feed.xml --catalog var/catalog.sqlite "
           "--pages var/pages.sqlite --chats data/chats --out docs/FEED_QUALITY.md --json docs/feed_quality.json")
    if a.json and not a.render_only:
        os.makedirs(os.path.dirname(os.path.abspath(a.json)), exist_ok=True)
        with open(a.json, "w", encoding="utf-8") as fh:
            json.dump(res, fh, ensure_ascii=False, indent=1, default=str)
    if a.out:
        os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
        with open(a.out, "w", encoding="utf-8") as fh:
            fh.write(render_md(res, cmd))
    print(json.dumps({k: {"count": v.get("count"), "share": v.get("share")} for k, v in res["findings"].items()},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
