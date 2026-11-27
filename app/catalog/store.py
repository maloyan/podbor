"""Read API of the catalog (module A). Pure Python + SQLite, no model."""
from __future__ import annotations

import json
import re
import sqlite3
import threading
from collections import Counter
from decimal import Decimal

from .models import Category, LineHit, LookupHit, NeedHit, Offer, OutsideHit, PickResult, VariantMatrix, VendorHit
from .names import BUYER_NOTES
from .names import platform_fit, platform_hint
from .names import platforms as _platforms
from .search import GENERIC, LICENCE_WORDS, SOFT, Speller, build_match, cyr2lat, fix_lookalikes, lat2cyr, query_tokens, tokens
from .variants import line_variants as _line_variants
from .variants import DEFAULTS, _apply_slots, _distinct, _match, _norm_slot, platform_filter, soft_defaults
from .variants import pick_offer as _pick_offer
from .variants import price_offer as _price_offer

_LINE_COLS = ("line_id, title, vendor, category_id, category_path, n_offers, n_priced, n_available, "
              "price_min, is_russian, russian_source, russian_url, family_id")
_NL = 13  # number of line columns
_REG = "Номер записи в реестре отечественного ПО"
_OFFER_COLS = ("id, line_id, name, display_name, article, vendor_code, vendor, category_id, url, price, available, "
               "band_from, band_to, band_unit, qty_min, qty_max, price_unit, pack_size, edition, license_kind, "
               "term_months, org_type, delivery, product_type, sales_notes, description, params_json, is_russian, "
               "russian_source, russian_url, buyer, support_level, support_months, purpose, arch, "
               "(SELECT family_id FROM lines WHERE lines.line_id=offers.line_id)")


class Catalog:
    def __init__(self, path: str):
        self.path = path
        self._local = threading.local()
        con = self._con()
        self._cat_path = {r[0]: r[1] for r in con.execute("SELECT id, path FROM categories")}
        self._speller: Speller | None = None

    # ---------- plumbing ----------
    def _con(self) -> sqlite3.Connection:
        con = getattr(self._local, "con", None)
        if con is None:
            con = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True, check_same_thread=False)
            con.execute("PRAGMA cache_size=-64000")
            con.execute("PRAGMA mmap_size=536870912")
            self._local.con = con
        return con

    def _speller_get(self) -> Speller:
        if self._speller is None:
            self._speller = Speller([r[0] for r in self._con().execute("SELECT token FROM vocab")])
        return self._speller

    def _line_hit(self, r, score: float = 0.0) -> LineHit:
        n_new, reg, plats = self._line_extra(r[0])
        return LineHit(line_id=r[0], title=_ue(r[1]), vendor=r[2], category_id=r[3], category_path=r[4] or "",
                       n_offers=r[5], n_priced=r[6], n_available=r[7],
                       price_min=Decimal(r[8]) if r[8] else None, is_russian=bool(r[9]),
                       russian_source=r[10], russian_url=r[11], family_id=r[12], score=round(score, 3),
                       n_priced_new=n_new, russian_registry_no=reg, platforms=plats, platform_unknown=not plats,
                       **self._addon_info(r[0], r[1], r[2]), **self._line_unit_fields(r[0]))

    def _line_unit_fields(self, line_id: str) -> dict:
        from .units import UNIT_LABEL

        k, src = self._line_unit(line_id)
        return {"unit_kind": k, "unit_label": UNIT_LABEL[k], "unit_source": src}

    def _vendor_lines(self, vendor: str) -> list[tuple[str, str, int]]:
        cache = self.__dict__.setdefault("_vlines_cache", {})
        if vendor not in cache:
            cache[vendor] = self._con().execute(
                "SELECT line_id, title, n_priced FROM lines WHERE vendor=?", (vendor,)).fetchall()
        return cache[vendor]

    def _addon_info(self, line_id: str, title: str, vendor: str) -> dict:
        """{is_addon, addon_of}: the line is an add-on, connector, plug-in, module or support line by its title words
        (ADDON_TITLE), or a base title of the same vendor + an add-on word («MDaemon AntiVirus», «MDaemon ActiveSync»).
        addon_of = the longest base title of the vendor that starts this title, priced lines first."""
        cache = self.__dict__.setdefault("_addon_cache", {})
        if line_id in cache:
            return cache[line_id]
        tt = tokens(title)
        base = None
        for lid, t2, npr in sorted(self._vendor_lines(vendor), key=lambda x: (-len(tokens(x[1])), -x[2])):
            bt = tokens(t2)
            if lid == line_id or not bt or len(bt) >= len(tt) or tt[:len(bt)] != bt or ADDON_TITLE.search(t2):
                continue
            base = (t2, tt[len(bt):])
            break
        is_addon = bool(ADDON_TITLE.search(title)) or bool(base and ADDON_AFTER_BASE.match("".join(base[1])))
        out = {"is_addon": is_addon, "addon_of": base[0] if (is_addon and base) else None}
        cache[line_id] = out
        return out

    def exactly_named(self, query: str | None, h: LineHit) -> bool:
        """The query names this line exactly: its title words without the vendor brand (and version numbers) are the
        query words without licence and stop words («Revit» = «Autodesk Revit», «КриптоПро Ключ»)."""
        from .names import vendor_brand

        if not query:
            return False
        brand = {f for t in tokens(vendor_brand(h.vendor)) for f in _forms(t)}
        q = [t for t in query_tokens(query) if t not in LICENCE_WORDS and t not in STOP_TITLE and not (_forms(t) & brand)]
        tt = [t for t in tokens(h.title) if t not in STOP_TITLE and not (_forms(t) & brand)]
        if not q:
            return False
        if len(q) == len(tt) and all(any(_tok_match(a, b) for b in tt) for a in q):
            return True
        # camel words split in the title («AutoCAD» = auto + cad) against one client word («автокад»)
        return "".join(tt) in _forms("".join(q))

    def _vendor_size(self, vendor: str) -> int:
        cache = self.__dict__.setdefault("_vsize", {})
        if vendor not in cache:
            cache[vendor] = self._con().execute("SELECT count(*) FROM lines WHERE vendor=?", (vendor,)).fetchone()[0]
        return cache[vendor]

    def _owner_vendor(self, query: str | None, hits: list[LineHit]) -> str | None:
        """The vendor that owns the product name of the query: among the hits whose title (without their brand)
        starts with the query words or is exactly named, the vendor with the most lines in the catalog (Autodesk for
        «Revit», not a maker of Revit plug-ins)."""
        from .names import vendor_brand

        q = [t for t in query_tokens(query or "") if t not in LICENCE_WORDS and t not in STOP_TITLE]
        if not q:
            return None
        cands = []
        for h in hits:
            brand = {f for t in tokens(vendor_brand(h.vendor)) for f in _forms(t)}
            tt = [t for t in tokens(h.title) if t not in STOP_TITLE and not (_forms(t) & brand)]
            joined = "".join(tt)
            if (tt and all(any(_tok_match(a, b) for b in tt[:len(q) + 1]) for a in q)) or \
                    any(joined.startswith(f) for f in _forms("".join(q))):
                cands.append(h.vendor)
        return max(cands, key=self._vendor_size) if cands else None

    def _priced_first(self, query: str | None, hits: list[LineHit]) -> list[LineHit]:
        """Lines with a price first (stable); a line with no price stays in place only when the query names it
        exactly (the client asked for that product: the agent says «есть в каталоге, цена по запросу»)."""
        if not query or ASK_SPECIAL.search(query):
            return hits  # legalization, upgrade, renewal, support: the generation and kind rules order the lines
        named = {h.line_id for h in hits if self.exactly_named(query, h)}
        head = [h for h in hits[:1] if h.why == "новая версия того же продукта"]  # the generation rule leads
        rest = hits[len(head):]
        if not rest:
            return hits
        owner = self._owner_vendor(query, rest)
        lead = [h for h in rest if h.line_id in named and h.vendor == owner][:1]
        if lead:  # the owner's line that the client named exactly («Revit» = Autodesk Revit), even with no price
            rest = lead + [h for h in rest if h is not lead[0]]
        # inside the vendor of the best hit only: another vendor's priced add-on («Modplus AutoCAD») never jumps over
        # the product owner's lines
        v0 = rest[0].vendor
        pos = [i for i, h in enumerate(rest) if h.vendor == v0]
        mine = sorted((rest[i] for i in pos), key=lambda h: (h.line_id not in named, h.n_priced == 0 and h.line_id not in named))
        out = list(rest)
        for i, h in zip(pos, mine):
            out[i] = h
        return head + out

    def product_state(self, text: str) -> dict:
        """Three states of a product the client names (item 15):
        {"state": "priced" | "no_price" | "not_in_catalog", "line": LineHit | None, "vendor": VendorHit | None,
         "say": one Russian sentence}. priced = a line that the text names has a price; no_price = the line is in the
        catalog but has no price («есть в каталоге, цена по запросу у менеджера»); not_in_catalog = no line is named
        (vendor tells whether the vendor itself is in the catalog)."""
        v = self.vendor_known(text)
        hits = self.search_lines(text, limit=8)
        named = [h for h in hits if self.exactly_named(text, h)]
        if not named:
            qt = [t for t in query_tokens(text) if t not in LICENCE_WORDS and t not in STOP_TITLE]
            named = [h for h in hits if qt and _cover(qt, tokens(h.title) + tokens(h.vendor)) == 1.0]
        if not named:
            named = self._edition_named(text, hits)  # «AnyDesk Solo»: the title + an edition of its offers (item 6)
        owner = self._owner_vendor(text, hits)
        own = [h for h in hits if h.vendor == owner] if owner else []
        named = [h for h in named if h.vendor == owner] or own[:1] or named
        line = next((h for h in named if h.n_priced > 0), named[0] if named else None)
        if line is not None and line.n_priced > 0:
            return {"state": "priced", "line": line, "vendor": v,
                    "say": f"«{line.title}» есть в каталоге, от {line.price_min} руб."}
        if line is not None:
            return {"state": "no_price", "line": line, "vendor": v,
                    "say": f"«{line.title}» есть в каталоге, но цены в фиде нет: цена по запросу у менеджера."}
        say = (f"Вендор {v.vendor} в каталоге есть, а такого продукта нет." if v
               else "Такого продукта и вендора в каталоге нет.")
        return {"state": "not_in_catalog", "line": None, "vendor": v, "say": say}

    def _edition_named(self, text: str, hits: list[LineHit]) -> list[LineHit]:
        """Lines whose title holds at least half of the client's product words and whose offer names hold the rest
        («AnyDesk Solo»: title «AnyDesk», offer «AnyDesk (лицензия на 1 год), Solo»)."""
        qt = [t for t in query_tokens(text) if t not in LICENCE_WORDS and t not in STOP_TITLE and not t.isdigit()]
        if not qt:
            return []
        out = []
        for h in hits[:5]:
            tt = tokens(h.title) + tokens(h.vendor)
            rest = [t for t in qt if not _strict_cov(t, tt)]
            core = [t for t in qt if t not in rest]
            if not rest or not core or len(core) < len(rest):
                continue
            names = [tokens(o.name or "") for o in self._offers_of(h.line_id)[:400]]
            if all(any(_strict_cov(t, nt) for nt in names) for t in rest):
                out.append(h)
        return out

    def _addon_order(self, query: str | None, hits: list[LineHit]) -> list[LineHit]:
        """Base products before add-ons (stable), unless the query names the add-on's own words («MDaemon ActiveSync»).
        Each add-on keeps a note «дополнение к «<base>», не сам продукт»."""
        qt = query_tokens(query) if query else []
        named = set()
        for h in hits:
            if not h.is_addon:
                continue
            rest = tokens(h.title)
            if h.addon_of:
                rest = rest[len(tokens(h.addon_of)):]
            rest = [t for t in rest if t not in STOP_TITLE]
            if qt and any(_tok_match(q, t) for q in qt for t in rest):
                named.add(h.line_id)
            else:
                note = f"дополнение к «{h.addon_of}», не сам продукт" if h.addon_of else "дополнение или модуль, не сам продукт"
                h.note = f"{h.note}; {note}" if h.note and note not in h.note else (h.note or note)
        return sorted(hits, key=lambda h: h.is_addon and h.line_id not in named)

    def _edition_flag(self, query: str | None, hits: list[LineHit]) -> None:
        """An edition word of the query («Standard», «Pro», «Enterprise») that no hit title and no offer name of the
        top hits holds: every hit gets edition_absent (the word as typed), closest (the first base hit) and a note."""
        if not query or not hits:
            return
        from .variants import edition_forms

        words = [t for t in query_tokens(query) if _EDITION_WORD.fullmatch(t)]
        if not words:
            return
        top = [h for h in hits if h.vendor == hits[0].vendor][:5]  # the named product's vendor, not «PRO32 … Standard»
        con = self._con()
        for w in words:
            forms = edition_forms(w)
            if len(w) <= 2:
                # wave 12 (item P): a short edition word («Exchange SE») matches whole words only, never «server»
                ids = [h.line_id for h in top]
                from .search import BRAND_ALIASES as _BA  # noqa: PLC0415  («SE» of Astra = «Special Edition»)
                alts = [w.lower(), *[a.lower() for a in _BA.get(w.lower(), [])]]
                rx = re.compile(r"(?<![0-9a-zа-я])(?:" + "|".join(re.escape(a) for a in alts) + r")(?![0-9a-zа-я])")
                if any(rx.search(h.title.lower()) for h in top):
                    continue
                q = f"SELECT name_norm FROM offers WHERE line_id IN ({','.join('?' * len(ids))})"
                if any(rx.search(r[0] or "") for r in con.execute(q, ids)):
                    continue
            else:
                if any(_tok_match(f, t) for h in top for t in tokens(h.title) for f in forms):
                    continue
                ids = [h.line_id for h in top]
                q = (f"SELECT 1 FROM offers WHERE line_id IN ({','.join('?' * len(ids))}) AND ("
                     + " OR ".join("name_norm LIKE ?" for _ in forms) + ") LIMIT 1")
                if con.execute(q, (*ids, *[f"%{f}%" for f in forms])).fetchone():
                    continue
            m = re.search(r"(?<![\w])" + re.escape(w) + r"(?![\w])", query, re.I) or re.search(re.escape(w), query, re.I)
            typed = query[m.start():m.end()] if m else w
            core = [t for t in query_tokens(query) if t != w.lower() and len(t) >= 3]
            base = next((h for h in hits if not h.is_addon and core and
                         tokens(re.sub(re.escape(h.vendor or ""), "", h.title, flags=re.I))[:1]
                         and _tok_match(core[0], tokens(re.sub(re.escape(h.vendor or ""), "", h.title, flags=re.I))[0])),
                        None)
            if base is None:  # the first hit, if it shares ANY product word of the query (never an unrelated line)
                base = next((h for h in hits if not h.is_addon and any(
                    _tok_match(c, t) for c in core for t in tokens(h.title))), None)
            if base is None:
                # wave 14 (R05, OriginPro): no hit holds the client's product word, so no hit is «the closest line»; the
                # absent-edition sentence never names an unrelated product («Ближайшее: фотобарабан Sindoh»)
                return
            for h in hits:
                h.edition_absent, h.closest = typed, base.title
                note = f"Редакции «{typed}» в каталоге нет; ближайшее: «{base.title}»"
                h.note = f"{note}; {h.note}" if h.note else note
            return

    def _line_extra(self, line_id: str) -> tuple[int, str | None, list[str]]:
        """(priced offers a new commercial buyer can buy, registry record number of any offer or None, platforms of
        the line's offers)."""
        cache = self.__dict__.setdefault("_extra_cache", {})
        if line_id in cache:
            return cache[line_id]
        con = self._con()
        n_new = con.execute(
            "SELECT count(*) FROM offers WHERE line_id=? AND price IS NOT NULL AND license_kind IN ('new','subscription','other') "
            "AND coalesce(org_type,'') NOT IN ('academic','government','nonprofit') AND name NOT LIKE '%легализац%' "
            "AND name NOT LIKE '%GGK%' AND name NOT LIKE '%GGWA%'", (line_id,)).fetchone()[0]
        reg = None
        for (pj,) in con.execute("SELECT params_json FROM offers WHERE line_id=? AND params_json LIKE ? "
                                 "AND params_json NOT LIKE ? LIMIT 5",
                                 (line_id, f'%"{_REG}": [%', f'%"{_REG}": ["другое или отсутствует"]%')):
            vals = [v.strip() for v in json.loads(pj).get(_REG, []) if v.strip().lower() not in ("другое или отсутствует", "не определено", "")]
            m = next((re.search(r"\d+", v) for v in vals if re.search(r"\d+", v)), None)
            if m:
                reg = m.group(0)
                break
        plats: list[str] = []
        for d, nm in con.execute("SELECT DISTINCT substr(description, instr(description, 'Платформа:'), 400), "
                                 "CASE WHEN name LIKE '%для %' OR name LIKE '%for %' THEN name ELSE '' END FROM offers "
                                 "WHERE line_id=? LIMIT 400", (line_id,)):
            plats += _platforms(nm or "", d if d and d.startswith("Платформа:") else None, None)
        title = (con.execute("SELECT title FROM lines WHERE line_id=?", (line_id,)).fetchone() or [""])[0]
        plats = list(dict.fromkeys(plats + _platforms(title, None, None)))
        cache[line_id] = (n_new, reg, plats)
        return n_new, reg, plats

    def _offer(self, r) -> Offer:
        return Offer(
            id=r[0], line_id=r[1], name=_ue(r[2]), display_name=_ue(r[3]), article=r[4], vendor_code=r[5], vendor=r[6],
            category_id=r[7], category_path=self._cat_path.get(r[7], ""), url=r[8],
            price=Decimal(r[9]) if r[9] else None, available=bool(r[10]), band_from=r[11], band_to=r[12],
            band_unit=r[13], qty_min=r[14], qty_max=r[15], price_unit=r[16], pack_size=r[17], edition=r[18],
            license_kind=r[19], term_months=r[20], org_type=r[21], delivery=r[22], product_type=r[23],
            sales_notes=r[24], description=_ue(r[25]), params=json.loads(r[26] or "{}"), is_russian=bool(r[27]),
            russian_source=r[28], russian_url=r[29], buyer=r[30], buyer_note=BUYER_NOTES.get(r[30]),
            support_level=r[31], support_months=r[32], purpose=r[33], arch=r[34], family_id=r[35],
            platforms=_platforms(r[2], r[25], json.loads(r[26] or "{}")),
            **self._offer_unit(r),
            client_types=[v for v in json.loads(r[26] or "{}").get("Пользователь", []) if v in ("Юрлицо", "Физлицо", "НКО")],
        )

    def _offer_unit(self, r) -> dict:
        from .units import UNIT_LABEL, offer_unit

        title = self._title_of(r[1])
        kind, src = offer_unit(r[2], json.loads(r[26] or "{}"), r[13], r[23], r[6], title)
        if kind == "unknown":
            lu = self._line_unit(r[1])
            if lu[0] != "unknown":
                # wave 11: the kind comes from OTHER offers of the line (or a vendor rule): kept for the code gates,
                # but never stated to the client as a fact of this offer
                kind, src = lu[0], "line"
        return {"unit_kind": kind, "unit_label": UNIT_LABEL[kind], "unit_source": src}

    def _title_of(self, line_id: str) -> str:
        cache = self.__dict__.setdefault("_title_cache", {})
        if line_id not in cache:
            cache[line_id] = (self._con().execute("SELECT title FROM lines WHERE line_id=?", (line_id,)).fetchone() or [""])[0]
        return cache[line_id]

    def _line_unit(self, line_id: str) -> tuple[str, str]:
        """Unit of a line: the most common unit of its offers' names and params (priced first), else the vendor rule."""
        from .units import offer_unit

        cache = self.__dict__.setdefault("_lunit_cache", {})
        if line_id in cache:
            return cache[line_id]
        cache[line_id] = ("unknown", "unknown")  # no recursion through _offer
        rows = self._con().execute(
            "SELECT name, params_json, band_unit, product_type, vendor FROM offers WHERE line_id=? "
            "ORDER BY price IS NULL LIMIT 60", (line_id,)).fetchall()
        title = self._title_of(line_id)
        got = Counter()
        rule = None
        for name, pj, bu, pt, vendor in rows:
            k, src = offer_unit(name, json.loads(pj or "{}"), bu, pt, vendor, title)
            if src in ("name", "param"):
                got[(k, src)] += 1
            elif src == "vendor_rule":
                rule = (k, src)
        res = got.most_common(1)[0][0] if got else (rule or ("unknown", "unknown"))
        cache[line_id] = res
        return res

    def _offers_where(self, where: str, args: tuple = (), limit: int | None = None) -> list[Offer]:
        sql = f"SELECT {_OFFER_COLS} FROM offers WHERE {where}"
        if limit:
            sql += f" LIMIT {int(limit)}"
        return [self._offer(r) for r in self._con().execute(sql, args)]

    def _offers_of(self, line_id: str) -> list[Offer]:
        return self._offers_where("line_id=?", (line_id,))

    def get_line(self, line_id: str) -> LineHit | None:
        r = self._con().execute(f"SELECT {_LINE_COLS} FROM lines WHERE line_id=?", (line_id,)).fetchone()
        return self._line_hit(r) if r else None

    # ---------- wave 12 (R04b): catalog facts against a false absence ----------
    def offer_dicts(self, line_id: str) -> list[dict]:
        """price_unit, pack_size and band of every offer of the line (for names.pack_claim_ok)."""
        rows = self._con().execute("SELECT id, price_unit, pack_size, band_from, band_to, price_num FROM offers "
                                   "WHERE line_id=?", (line_id,)).fetchall()
        return [{"id": r[0], "price_unit": r[1], "pack_size": r[2], "band_from": r[3], "band_to": r[4],
                 "priced": bool(r[5])} for r in rows]

    def priced_offers_like(self, line_id: str, text: str, limit: int = 3) -> list[Offer]:
        """The priced offers of the line ranked by the client's words (synonyms applied: «установочный пакет» =
        «установочный комплект»); with no shared word, the cheapest priced offers. Empty = the line has no price.
        Used before any «цена по запросу» claim about a line (record 102168: 31 priced offers, «установочный
        комплект» 1 680 ₽)."""
        offers = [o for o in self._offers_of(line_id) if o.price]
        if not offers:
            return []
        title = set(tokens(self._title_of(line_id)))
        qt = [t for t in query_tokens(text or "") if t not in title and t not in LICENCE_WORDS and len(t) >= 3]

        def score(o: Offer) -> tuple:
            nt = tokens(o.name or "")
            hit = sum(1 for q in qt if any(n.startswith(q[:5]) or q.startswith(n[:5]) for n in nt if len(n) >= 3))
            return (-hit, o.price)
        return sorted(offers, key=score)[:limit]

    def article_family(self, line_id: str) -> str | None:
        """Dr.Web product family by the article prefix of the line's offers: LBW workstations, LBS servers, LBG
        gateways, LBM mail, LBP mobile (wave 12, item P: «Desktop Security Suite» is LBW, never a gateway)."""
        cache = self.__dict__.setdefault("_fam_cache", {})
        if line_id not in cache:
            rows = self._con().execute("SELECT substr(article,1,3), count(*) FROM offers WHERE line_id=? AND article "
                                       "LIKE 'LB_-%' GROUP BY 1 ORDER BY 2 DESC", (line_id,)).fetchall()
            cache[line_id] = DRWEB_FAMILY.get((rows[0][0] or "").upper()) if rows else None
        return cache[line_id]

    def _drweb_family_order(self, query: str | None, hits: list[LineHit]) -> list[LineHit]:
        """A Dr.Web request names a family («Desktop Security Suite», рабочие станции, ПК): the lines of that family
        first, the other families of the vendor after them. No family named: the order stays."""
        if not query or not hits:
            return hits
        want = None
        for rx, fam in DRWEB_WANT:
            if rx.search(query):
                want = fam
                break
        if want is None or not any(self.article_family(h.line_id) for h in hits[:8]):
            return hits
        if want != "workstation" and not any(self.article_family(h.line_id) == want for h in hits):
            return hits
        if want == "workstation" and not any(self.article_family(h.line_id) == want for h in hits):
            extra = [self.get_line(lid) for lid in ("drweb/комплексная-защита", "drweb/комплексная-защита-+-центр-управления")]
            hits = [h for h in extra if h is not None] + hits
        return sorted(hits, key=lambda h: (self.article_family(h.line_id) is not None
                                           and self.article_family(h.line_id) != want))

    def same_line_priced(self, text: str, limit: int = 3) -> list[Offer]:
        """The priced base licences of the line that the text names, one per term (the cheapest, a workstation
        licence first): for a page or a version the feed lacks (record 102638 «КриптоАРМ версии 6»: annual 525279
        1 450 ₽, perpetual 525278 2 900 ₽). Updates, support certificates and add-ons are left out."""
        core = re.sub(r"\(?\s*(?:лицензи\w*\s+)?верси\w*\s*\d+(?:[.,]\d+)*\s*\)?|\bv\.?\s*\d+(?:[.,]\d+)*", " ",
                      text or "", flags=re.I)  # the version the feed lacks is not a search word
        hits = self.search_lines(core, limit=3)
        hit = next((h for h in hits if h.n_priced), None)
        if hit is None:
            return []
        offers = [o for o in self._offers_of(hit.line_id) if o.price and o.license_kind in ("new", None)
                  and o.term_months is not None]
        best: dict[int, Offer] = {}
        for o in sorted(offers, key=lambda o: (o.price, not re.search(r"рабоч\w* мест", o.name or "", re.I))):
            best.setdefault(int(o.term_months), o)
        return sorted(best.values(), key=lambda o: (o.term_months == 0, o.term_months))[:limit]

    # ---------- API ----------
    def categories(self) -> list[Category]:
        if getattr(self, "_cats", None) is None:
            self._cats = self._categories()
        return list(self._cats)

    def _categories(self) -> list[Category]:
        rows = self._con().execute(
            """SELECT o.category_id, count(*), sum(o.price IS NOT NULL),
                      (SELECT count(*) FROM line_categories lc WHERE lc.category_id=o.category_id)
               FROM offers o GROUP BY o.category_id ORDER BY count(*) DESC"""
        ).fetchall()
        return [Category(id=r[0], path=self._cat_path.get(r[0], ""), n_offers=r[1], n_priced=r[2], n_lines=r[3])
                for r in rows]

    def get_offer(self, offer_id: str) -> Offer | None:
        res = self._offers_where("id=?", (str(offer_id),))
        return res[0] if res else None

    def search_lines(self, query: str | None = None, *, category_ids: list[int] | None = None,
                     vendor: str | None = None, russian_only: bool = False,
                     product_type: str | None = None, priced_only: bool = False,
                     limit: int = 8, quantity: int | None = None, license_kind: str | None = None,
                     platform: list[str] | None = None, retry: bool = True) -> list[LineHit]:
        """Find product lines. Ranking = text match (bm25) + boost for priced and available offers.
        A line whose title STARTS with the named product, of the vendor that owns that name, outranks a line that
        names it only as a target («Kaspersky Security для Microsoft Office 365» for «майкрософт офис»).
        Words found only in offer names («компас-строитель v23») bring the lines of those offers, with the offer
        ids and licence kinds. quantity: each hit says fits_quantity (a priced offer buys that many seats with no
        minimum raise) and price_for_quantity when one exact default pick exists; lines that do not fit rank lower."""
        kw = dict(category_ids=category_ids, vendor=vendor, russian_only=russian_only, product_type=product_type,
                  priced_only=priced_only, limit=max(limit, 30) if quantity else max(limit, 12))  # rank on 12+
        hits = self._search(query, **kw)
        if retry and query and not self._full_hit(query, hits):
            from .search import successor as _successor

            succ = _successor(query)
            if succ is not None:  # a renamed vendor («Acronis» → Киберпротект): the successor's lines, labelled
                got = self._search(succ[0], **kw)
                if got:
                    for h in got:
                        h.note = f"{succ[1]}; {h.note}" if h.note else succ[1]
                        h.query_used = succ[0].strip()
                    hits, query = got, succ[0]
        if retry and query and not self._full_hit(query, hits) and not (hits and hits[0].query_used):
            # wave 10, item 1: a noisy phrase («я хотел пока только месяц microsoft 365 персональный») gives no line
            # or only lines that share a filler word; retry with the product words only (anchors: Latin words,
            # vendor brands, product head words), and keep only lines that hold every anchor of those words
            found: list[tuple[str, list[LineHit]]] = []
            sets = self._word_sets(query)
            for alt, score in sets:
                if alt == " ".join(query_tokens(query)) or any(set(alt.split()) & set(a.split()) for a, _ in found):
                    continue  # the second phrase must name another product («vdi» and «revit»)
                if found and (score < 0.6 * sets[0][1] or not any(self._anchor_weight(t) >= 1.0 for t in alt.split())):
                    break  # a second product only when it is named as strongly as the first
                anc = [t for t in alt.split() if self._anchor(t)]
                got = [h for h in self._search(alt, **kw) if all(_strict_cov(t, tokens(h.title) + tokens(h.vendor))
                                                                for t in anc)]
                for h in got:
                    h.query_used = alt
                if got:
                    found.append((alt, got))
                if len(found) == 2 or (found and not got):
                    break
            if found:
                query = found[0][0]
                if len(found) == 1:
                    hits = found[0][1]
                else:  # two products named: their lines in turn
                    a, b = found[0][1], found[1][1]
                    mixed = [h for pair in zip(a[:3], b[:3]) for h in pair] + a[3:] + b[3:]
                    hits = list({h.line_id: h for h in reversed(mixed)}.values())[::-1]
        hits = self._generation_first(query, hits)
        hits = self._addon_order(query, hits)
        hits = self._priced_first(query, hits)
        self._edition_flag(query, hits)
        hits = self._platform_order(hits, platform)
        hits = self._drweb_family_order(query, hits)
        if not (query and ASK_SPECIAL.search(query)) and not license_kind:
            for h in hits:
                if h.n_priced and not h.n_priced_new and h.note is None:
                    h.note = "только продление/техподдержка"
        if not quantity:
            return hits[:limit]
        from .variants import quantity_fit

        seat: dict[str, bool] = {}
        for h in hits:
            ok, pick, seat[h.line_id] = quantity_fit(self, h.line_id, int(quantity), license_kind)
            h.fits_quantity = ok
            if pick is not None:
                h.price_for_quantity, h.offer_for_quantity = pick.total, pick.offer.id
        # stable: text rank inside each group; seat licences before per-server, storage and media-kit lines; a line with
        # a priced pick before one without; niche environments (virtual and cloud desktops, storage, gateways) last
        hits.sort(key=lambda h: (not h.fits_quantity, not seat[h.line_id], h.offer_for_quantity is None,
                                 bool(_NICHE_ENV.search(h.title))))
        return hits[:limit]

    # ---------- product words of a noisy phrase (wave 10, item 1) ----------
    _LAT_COMMON = {"the", "and", "for", "need", "want", "price", "how", "much", "year", "years", "please", "hello",
                   "license", "licence", "cost", "buy", "new", "with", "from", "pro", "web", "com", "www", "http",
                   "https", "ru", "inn", "pcs", "per", "one", "all"}
    # Latin edition and class words: covered words, never an anchor on their own («premium» alone is not a product)
    _LAT_GENERIC = {"premium", "professional", "standard", "standart", "enterprise", "server", "security", "office",
                    "data", "platform", "studio", "cloud", "basic", "advanced", "ultimate", "home", "business",
                    "edition", "client", "desktop", "suite", "total", "plus", "lite", "universal", "subscription",
                    "support", "extended", "life", "cycle", "unlimited", "self", "hosted", "manager", "center",
                    "centre", "mail", "email", "gateway", "secure", "media", "pack", "design", "network", "system",
                    "corporate", "concurrent", "reader", "content", "team", "teams", "online", "box", "oem", "key",
                    "linux", "windows server", "service", "services", "cal", "device", "user", "users"}

    def _brand_forms(self) -> dict[str, int]:
        """Forms (both scripts and brand aliases) of every vendor brand word of 3+ letters -> the number of catalog
        lines of vendors with that word; generic company words excluded."""
        got = self.__dict__.get("_brand_set")
        if got is not None:
            return got
        from .names import vendor_brand
        from .search import variants as _variants

        out: Counter = Counter()
        for vendor, n in self._con().execute("SELECT vendor, count(*) FROM lines GROUP BY vendor"):
            fs: set[str] = set()
            for t in tokens(vendor_brand(vendor or "")):
                if len(t) >= 3 and t not in _VENDOR_GENERIC and not t.isdigit():
                    fs |= {f for v in _variants(t) for f in (v, cyr2lat(v), lat2cyr(v)) if len(f) >= 3}
            for f in fs:
                out[f] += n
        self._brand_set = dict(out)
        return self._brand_set

    def _head_words(self) -> set[str]:
        """Cyrillic product head words: the first two title words of a line after its vendor brand («континент»,
        «криптопро», «кронос»), 5+ letters."""
        got = self.__dict__.get("_head_set")
        if got is not None:
            return got
        from .names import vendor_brand

        out: set[str] = set()
        for title, vendor in self._con().execute("SELECT title, vendor FROM lines"):
            brand = set(tokens(vendor_brand(vendor or "")))
            tt = [t for t in tokens(title) if t not in brand and t not in STOP_TITLE and not t.isdigit()]
            out |= {t for t in tt[:2] if len(t) >= 5 and re.fullmatch(r"[а-я]+", t)}
        self._head_set = out
        return out

    def _df(self, tok: str) -> int:
        cache = self.__dict__.setdefault("_df_cache", {})
        if tok not in cache:
            row = self._run_match("SELECT count(*) FROM lines_fts WHERE lines_fts MATCH ?", build_match([tok]), [])
            cache[tok] = int(row[0][0]) if row else 0
        return cache[tok]

    def _anchor(self, t: str) -> bool:
        if t.isdigit() or len(t) < 2:
            return False
        from .search import has_cyr, has_lat, variants as _variants

        return self._anchor_weight(t) > 0

    def _anchor_weight(self, t: str) -> float:
        """1.0 = a vendor brand or a Latin product word; 0.4 = a Cyrillic product head word; 0 = no anchor."""
        if t.isdigit() or len(t) < 2 or _VERSION.fullmatch(t):  # «v23», «5.0»: a version, not a product
            return 0.0
        from .search import has_cyr, has_lat, variants as _variants

        forms = {f for v in _variants(t) for f in (v, cyr2lat(v), lat2cyr(v))}
        bf = self._brand_forms()
        n_brand = max((bf.get(f, 0) for f in forms), default=0)
        # a vendor word that most catalog lines with it belong to that vendor («касперского»), not a class word that a
        # small vendor also holds («linux», «сервер»)
        if t not in self._LAT_GENERIC and n_brand and n_brand >= 0.3 * self._df(t):
            return 1.0
        if has_lat(t) and not has_cyr(t):
            return 1.0 if ((len(t) >= 3 or bool(re.search(r"\d", t))) and t not in self._LAT_COMMON
                           and t not in self._LAT_GENERIC) else 0.0
        if re.search(r"\d", t) and re.search(r"[а-я]", t):  # «1с», «р7»
            return 1.0
        return 0.4 if t in self._head_words() and self._df(t) <= 80 else 0.0

    def _full_hit(self, query: str, hits: list[LineHit]) -> bool:
        """The first search already holds a line with every anchor word of the query (a query with no anchor word is
        never retried: its words are not product names)."""
        toks = [t for t in query_tokens(query) if t not in LICENCE_WORDS and self._anchor(t)]
        if not toks:
            return True  # no product word: nothing to retry
        return bool(hits) and any(all(_strict_cov(t, tokens(h.title) + tokens(h.vendor)) for t in toks)
                                  for h in hits[:3])

    def product_words(self, text: str | None) -> str | None:
        """The product words of a noisy client phrase, in the client's order, or None: the words that one catalog line
        covers best, with at least one anchor word (a Latin word, a vendor brand, a product head word). Rank: the
        rare anchors first (idf), other covered words count a little. Never a phrase of filler words only."""
        c = self.product_word_sets(text)
        return c[0] if c else None

    def product_word_sets(self, text: str | None, n: int = 3) -> list[str]:
        """Up to n distinct product phrases of product_words, best first."""
        return [k for k, _ in self._word_sets(text, n)]

    def _word_sets(self, text: str | None, n: int = 3) -> list[tuple[str, float]]:
        import math

        toks = list(dict.fromkeys(query_tokens(text or "")))
        toks = [t for t in toks if t not in LICENCE_WORDS] or toks
        weight = {t: self._anchor_weight(t) for t in toks}
        anchors = [t for t in toks if weight[t] > 0]
        if not anchors:
            return []
        rows = self._run_match("SELECT l.line_id, l.title, l.vendor FROM lines_fts JOIN lines l ON l.rid=lines_fts.rowid "
                               "WHERE lines_fts MATCH ? ORDER BY bm25(lines_fts, 10.0, 4.0, 3.0, 1.0) LIMIT 400",
                               build_match(anchors, "or"), [])

        def idf(t: str) -> float:
            return math.log(15000.0 / (1 + self._df(t)))
        best: dict[str, float] = {}
        for _, title, vendor in rows:
            tt = tokens(title) + tokens(vendor)
            cov = [t for t in toks if (_strict_cov(t, tt) if not t.isdigit() else t in tt)]
            anc = [t for t in cov if weight[t] > 0]
            if not anc:
                continue
            s = sum(weight[t] * idf(t) for t in anc) + \
                0.2 * sum(idf(t) for t in cov if t not in anc and not t.isdigit()) + \
                0.5 * sum(1 for t in cov if t.isdigit())
            key = " ".join(cov)
            best[key] = max(best.get(key, 0.0), s)
        return sorted(best.items(), key=lambda x: -x[1])[:n]

    def _platform_order(self, hits: list[LineHit], platform: list[str] | None) -> list[LineHit]:
        """platform words given: drop lines whose platforms are known and none is hinted; lines that name a hinted
        platform first, lines with no platform data (platform_unknown) after them (stable)."""
        want = platform_hint(platform)
        if not want:
            return hits
        fits = {h.line_id: platform_fit(h.platforms, want) for h in hits}
        return sorted([h for h in hits if fits[h.line_id] > 0], key=lambda h: -fits[h.line_id])

    def _generation_first(self, query: str | None, hits: list[LineHit]) -> list[LineHit]:
        """A query that names a product generation («windows 10 pro») whose matching lines have no priced new
        licence: the nearest priced new version of the same product and edition goes first, why = «новая версия
        того же продукта». Not when the client's words ask for legalization, upgrade, renewal, support or academic."""
        if query and hits and ASK_SPECIAL.search(query):
            kind = next((k for rx, k in _ASK_KIND if rx.search(query)), None)
            if kind:  # «windows 10 pro легализация»: lines that sell the asked kind first (stable)
                con = self._con()
                has = {h.line_id for h in hits if con.execute(
                    "SELECT 1 FROM offers WHERE line_id=? AND license_kind=? LIMIT 1", (h.line_id, kind)).fetchone()}
                hits = sorted(hits, key=lambda h: h.line_id not in has)
            return hits
        if not query or not hits or hits[0].n_priced_new > 0:
            return hits
        g = self.generation(query)
        if not g or any(h.n_priced_new > 0 and h.vendor == g["vendor"] and all(w in tokens(h.title) for w in g["core"])
                        and _gen_ver(tokens(h.title), g["version"]) == g["version"] for h in hits):
            return hits
        newer = self.newer_priced(query, limit=1)
        if not newer:
            return hits
        return newer + [h for h in hits if h.line_id != newer[0].line_id]

    def _search(self, query: str | None, *, category_ids, vendor, russian_only, product_type, priced_only,
                limit: int) -> list[LineHit]:
        filt, args = [], []
        if category_ids:
            filt.append(f"l.line_id IN (SELECT line_id FROM line_categories WHERE category_id IN ({','.join('?' * len(category_ids))}))")
            args.extend(int(c) for c in category_ids)
        if vendor:
            filt.append("(l.vendor=? OR l.vendor_slug=? OR lower(l.vendor) LIKE ?)")
            args.extend([vendor, vendor.lower(), f"%{vendor.lower()}%"])
        if russian_only:
            filt.append("l.is_russian=1")
        if product_type:
            filt.append("l.product_type=?")
            args.append(product_type)
        if priced_only:
            filt.append("l.n_priced>0")
        fsql = (" AND " + " AND ".join(filt)) if filt else ""
        cols = ", ".join("l." + c.strip() for c in _LINE_COLS.split(","))
        con = self._con()
        if not query or not tokens(query):
            rows = con.execute(f"SELECT {cols}, l.boost FROM lines l WHERE 1=1 {fsql} ORDER BY l.boost DESC, l.n_offers DESC LIMIT ?",
                               (*args, limit)).fetchall()
            return [self._line_hit(r[:-1], r[-1]) for r in rows]
        toks = list(dict.fromkeys(query_tokens(query)))
        core = [t for t in toks if t not in LICENCE_WORDS]
        if core and len(core) < len(toks):
            toks = core  # «бессрочная на одно рабочее место» describes the offer, not the line
        sql = (f"SELECT {cols}, l.boost, bm25(lines_fts, 10.0, 4.0, 3.0, 1.0) FROM lines_fts JOIN lines l ON l.rid=lines_fts.rowid "
               f"WHERE lines_fts MATCH ? {fsql} ORDER BY bm25(lines_fts, 10.0, 4.0, 3.0, 1.0) LIMIT 300")
        rows = self._run_match(sql, build_match(toks, "and"), args)
        if not rows:
            sp = self._speller_get()
            fixed = [sp.fix(t) or t for t in toks]
            if fixed != toks:
                rows = self._run_match(sql, build_match(fixed, "and"), args)
                toks = fixed
        if not rows and len(toks) > 1:
            hard = [t for t in toks if t not in SOFT]
            if hard and len(hard) < len(toks):
                rows = self._run_match(sql, build_match(hard, "and"), args)
                if rows:
                    toks = hard
        or_mode = False
        if not rows and len(toks) > 1:
            rows = self._run_match(sql, build_match(toks, "or"), args)
            or_mode = True
        qn = " ".join(toks)
        scored = []
        top_bm = max((-r[-1] for r in rows), default=1.0) or 1.0
        starts = {r[0]: _cover(toks, tokens(r[1])[:len(toks)]) == 1.0 for r in rows}
        owners = Counter(r[2] for r in rows if starts[r[0]])
        top_owner = owners.most_common(1)[0][1] if owners else 0
        for r in rows:
            boost, bm = r[-2], r[-1] / top_bm * 10.0
            title_toks = tokens(r[1])
            cover = _cover(toks, title_toks)
            if or_mode and cover < 0.5:
                continue
            extra = len([t for t in title_toks if t not in GENERIC]) - len(toks)
            s = -bm + boost + 4.0 * cover - 0.15 * max(0, extra)
            joined, qj = "".join(title_toks), "".join(toks)
            rest = [t for t in title_toks if t not in GENERIC and t not in qj and cyr2lat(t) not in cyr2lat(qj)
                    and not any(_tok_match(q, t) for q in toks)] if cover == 1.0 else None
            if rest and all(_VERSION.fullmatch(t) for t in rest):
                s += 5.0  # the named product in one version («КриптоПро CSP 5.0»), not another product («… CSP TLS»)
            elif joined == qj:
                s += 4.0
            elif " ".join(title_toks).startswith(qn) or joined.startswith(qj):
                s += 2.0
            # The vendor that owns the named product (most titles start with it) outranks add-ons and targets.
            if starts[r[0]] and owners.get(r[2], 0) == top_owner:
                s += 6.0
            head = title_toks[:next((i for i, t in enumerate(title_toks) if t in ("для", "for")), len(title_toks))]
            head_cover = _cover(toks, head + tokens(r[2]))
            if head_cover < cover:
                s -= 6.0 * (cover - head_cover)  # the words are only the target platform
            scored.append((s, r))
        scored.sort(key=lambda x: -x[0])
        # A line that sells only renewals, upgrades or support certificates is not the product itself.
        head = scored[:20]
        for i, (sc, r) in enumerate(head):
            if not self._con().execute("SELECT 1 FROM offers WHERE line_id=? AND license_kind IN ('new','subscription','other') "
                                       "LIMIT 1", (r[0],)).fetchone():
                head[i] = (sc - 3.0, r)
        scored = sorted(head, key=lambda x: -x[0]) + scored[20:]
        hits = [self._line_hit(r[:-2], s) for s, r in scored[:limit]]
        if not any(_cover(toks, tokens(h.title)) == 1.0 for h in hits):
            hits = self._offer_name_lines(query, hits, fsql, args) + hits
            hits = list({h.line_id: h for h in reversed(hits)}.values())[::-1]
        return hits[:limit]

    def _offer_name_lines(self, query: str, hits: list[LineHit], fsql: str, args: list) -> list[LineHit]:
        """Lines whose OFFER names hold every query word, when no line title does. Each carries the matched offer
        ids, their licence kinds and a note («переход (cross-grade)»)."""
        from .variants import value_text

        offers = self._offers_by_name(query, limit=40)
        if not offers:
            return []
        top = max((h.score for h in hits), default=0.0) + 1.0
        by_line: dict[str, list[Offer]] = {}
        for o in offers:
            by_line.setdefault(o.line_id, []).append(o)
        out = []
        for lid, os_ in by_line.items():
            if fsql:
                ok = self._con().execute(f"SELECT 1 FROM lines l WHERE l.line_id=? {fsql}", (lid, *args)).fetchone()
                if not ok:
                    continue
            h = self.get_line(lid)
            if not h:
                continue
            kinds = list(dict.fromkeys(o.license_kind for o in os_))
            h.score = round(top, 3)
            h.matched_offer_ids = [o.id for o in os_[:10]]
            h.matched_license_kinds = kinds
            h.note = (f"Слова запроса есть только в названиях предложений этой линейки ({len(os_)} шт.), "
                      f"тип лицензии: {', '.join(value_text('license_kind', k) for k in kinds)}.")
            out.append(h)
        return out[:3]

    def _run_match(self, sql: str, match: str, args: list) -> list:
        try:
            return self._con().execute(sql, (match, *args)).fetchall()
        except sqlite3.OperationalError:
            return []

    def lookup(self, codes: list[str], vendor: str | None = None) -> list[LookupHit]:
        """Resolve each code: article (exact, prefix, * wildcard, one-typo fuzzy), offer id, shop URL,
        URL slug or a name. Each hit carries the line of its first offer and the price status.
        vendor (the vendor the client named): a fuzzy article match must belong to it.
        A bare number is an offer id only with 4+ digits or after «артикул», «код», «ID», «sku»; a short number is a
        quantity, never a code or a name. An article-like code («int-rst-pl», «MSI-B760-ZZZZ») never falls back to a
        loose word search: not_found with suggestions (feed articles very close to it) instead."""
        return [self._with_line(self._lookup_one(c, vendor)) for c in codes]

    def _with_line(self, h: LookupHit) -> LookupHit:
        if h.offers:
            h.line = self.get_line(h.offers[0].line_id)
            p = {o.price is not None for o in h.offers}
            h.price_status = "mixed" if len(p) > 1 else ("priced" if True in p else "no_price")
        return h

    def _codes(self) -> dict[str, list[str]]:
        if getattr(self, "_code_map", None) is None:
            m: dict[str, list[str]] = {}
            for code, oid in self._con().execute("SELECT vendor_code_lc, id FROM offers WHERE vendor_code_lc IS NOT NULL"):
                m.setdefault(_squash(code), []).append(oid)
            self._code_map = m
        return self._code_map

    def _fuzzy_article(self, c: str) -> tuple[str, list[str], bool] | None:
        """Feed article equal to c after look-alike and separator fixes (fuzzy=False), or within one edit
        (wrong, missing, extra or swapped character; fuzzy=True). Returns (key, offer ids, fuzzy)."""
        q = _squash(c)
        codes = self._codes()
        if q in codes:
            return q, codes[q], False
        if len(q) < 6:
            return None
        hits = sorted(k for k in codes if abs(len(k) - len(q)) <= 1 and _edit1(q, k) and _same_shape(q, k))
        if not hits:
            return None
        # Several articles one edit away: return them all, the agent asks which one.
        return hits[0], [i for k in hits for i in codes[k]], True

    def _vendor_ok(self, vendor: str | None):
        """A predicate on offers: the offer's vendor is the vendor the client named (None = any)."""
        if not vendor:
            return lambda o: True
        v = self.vendor_known(vendor)
        name = v.vendor if v else vendor
        low = name.lower()
        return lambda o: o.vendor == name or low in o.vendor.lower()

    def _suggest(self, c: str, limit: int = 3) -> list[str]:
        """Feed articles very close to c (difflib ratio >= 0.85 on the squashed form): «did you mean»."""
        import difflib

        q = _squash(c)
        if len(q) < 5:
            return []
        codes = self._codes()
        pool = [k for k in codes if k[:2] == q[:2] and abs(len(k) - len(q)) <= 2]
        keys = difflib.get_close_matches(q, pool, n=limit, cutoff=0.85)
        out = []
        for k in keys:
            o = self.get_offer(codes[k][0])
            if o and o.vendor_code and o.vendor_code not in out:
                out.append(o.vendor_code)
        return out

    def _lookup_one(self, code: str, vendor: str | None = None) -> LookupHit:
        raw = fix_lookalikes((code or "").strip())
        intro = re.match(r"^(?:артикул\w*|арт\.?|код\w*|sku|id\s*store|id|№)\s*[:№#.]?\s*", raw, re.I)
        if intro and raw[intro.end():].strip():
            raw = raw[intro.end():].strip()
        c = raw.lower()
        if not c:
            return LookupHit(code=code, status="not_found")

        def found(kind, offers, n=None, lines=None, **kw):
            return LookupHit(code=code, status="found", kind=kind, offers=offers[:10],
                             n_matched=n if n is not None else len(offers), lines=lines or [], **kw)

        if re.fullmatch(r"\d+", c):
            # a bare number: an offer id (4+ digits, or any length after «ID», «код», «артикул») or an exact article
            # after such a word; a short number is a quantity («50, я же писал»), never a code or a name
            if intro or len(c) >= 4:
                o = self.get_offer(c)
                if o:
                    return found("offer_id", [o])
            if intro:
                offers = self._offers_where("vendor_code_lc=?", (c,))
                if offers:
                    return found("article", offers)
            return LookupHit(code=code, status="not_found")
        if c.startswith("http") or c.startswith("/") or "store.softline.ru" in c:
            hit = self._lookup_url(c)
            if hit:
                kind, offers, lines, method = hit
                return found(kind, offers, lines=lines, method=method, fuzzy=method == "fuzzy")
        if "*" in c or "?" in c:
            pat = c.replace("[", "")
            offers = self._offers_where("vendor_code_lc GLOB ? OR url_code GLOB ?", (pat, pat), limit=200)
            if offers:
                return found("wildcard", offers)
        sq = _squash(c)
        article_like = (re.fullmatch(r"[0-9a-zа-я][0-9a-zа-я\-_./ ]{2,}", c) and re.search(r"\d", c) and len(c.split()) <= 2
                        and (len(sq) >= 5 and re.search(r"[a-zа-я]", sq) or bool(intro)))
        # a code, not a product name: one token with no Russian word («MSI-B760-ZZZZ», «int-rst-pl»); «компас-строитель
        # v23» names a product and goes to the name search
        code_like = bool(intro) or _CODE_LIKE.fullmatch(c) is not None or (
            bool(article_like) and len(c.split()) == 1 and not re.search(r"[а-я]{3,}", c))
        if article_like:
            offers = self._offers_where("vendor_code_lc=? OR url_code=?", (c, c))
            if offers:
                return found("article", offers)
            hi = c + "\uffff"
            offers = self._offers_where("(vendor_code_lc>=? AND vendor_code_lc<?) OR (url_code>=? AND url_code<?)",
                                        (c, hi, c, hi), limit=200)
            if offers:
                return found("prefix", offers)
        if article_like or code_like:
            fz = self._fuzzy_article(c)
            if fz:
                ok = self._vendor_ok(vendor)
                offers = [o for o in (self.get_offer(i) for i in fz[1][:40]) if o and ok(o)]
                if offers:
                    return found("article", offers, n=len(offers), fuzzy=fz[2],
                                 matched_code=offers[0].vendor_code if offers else fz[0])
        if code_like:
            # an article the feed does not hold: only a line whose title holds every part of the code as a whole word
            parts = [p for p in re.split(r"[-_./\s]+", c) if len(p) >= 2]
            lines = self.search_lines(raw, limit=3, retry=False) if parts else []
            lines = [h for h in lines if all(p in {t.lower() for t in re.split(r"[-_.\s,()/]+", h.title)} for p in parts)]
            if lines:
                return LookupHit(code=code, status="found", kind="name", lines=lines, n_matched=len(lines))
            return LookupHit(code=code, status="not_found", suggestions=self._suggest(c))
        lines = self.search_lines(raw, limit=3, retry=False)
        qt = query_tokens(raw)
        if lines and lines[0].matched_offer_ids:  # the words live only in offer names
            offers = [o for o in (self.get_offer(i) for i in lines[0].matched_offer_ids) if o]
            return found("offer_name", offers, lines=lines)
        if lines and any(_cover(qt, tokens(h.title)) == 1.0 for h in lines):
            return LookupHit(code=code, status="found", kind="name", lines=lines, n_matched=len(lines))
        offers = self._offers_by_name(raw)
        if not offers and lines:
            return LookupHit(code=code, status="found", kind="name", lines=lines, n_matched=len(lines))
        if offers:
            return found("offer_name", offers, lines=[h for h in (self.get_line(o.line_id) for o in offers[:3]) if h])
        return LookupHit(code=code, status="not_found")

    def _offers_by_name(self, text: str, limit: int = 20) -> list[Offer]:
        """Offers whose normalised name holds every query word (look-alike letters fixed on both sides).
        Used when no line title matches: words like «Компас-Строитель v23» live only in offer names."""
        toks = [t for t in query_tokens(text) if len(t) >= 2]
        if not toks:
            return []
        where = " AND ".join("name_norm LIKE ?" for _ in toks)
        args = tuple(f"%{t[:max(3, len(t) - 2)] if len(t) > 4 and not re.search(r'[0-9]', t) else t}%" for t in toks)
        offers = self._offers_where(where, args, limit=200)
        offers.sort(key=lambda o: o.price is None)  # price presence = in stock
        return offers[:limit]

    def _vendor_slugs(self) -> set[str]:
        if getattr(self, "_vslugs", None) is None:
            self._vslugs = {r[0] for r in self._con().execute("SELECT DISTINCT vendor_slug FROM lines WHERE vendor_slug<>''")}
        return self._vslugs

    def _lookup_url(self, c: str):
        """A shop URL -> (kind, offers, lines, method). Product pages are /<vendor slug>/<page slug>/; offer pages
        end with -<offer id>. Order: the URL of an offer; the offer id in the URL (offer_id_in_url); the article in
        the slug, also when the offer id is gone from the feed (article_in_slug, or fuzzy at one typo); the page
        slug words against the vendor's line titles (slug_words); the vendor page (vendor_page)."""
        c = re.sub(r"[?#].*$", "", c)
        if not c.startswith("http") and "store.softline.ru" in c:
            c = "https://" + c[c.index("store.softline.ru"):]
        offers = self._offers_where("url=?", (c,)) or self._offers_where("url=?", (c.rstrip("/") + "/",))
        if offers:
            return "url", offers, [], "offer_id_in_url"
        path = re.sub(r"^https?://[^/]+", "", c).strip("/")
        segs = [s for s in path.split("/") if s]
        if not segs:
            return None
        vslug = segs[0]
        if len(segs) == 1:
            lines = self.search_lines(None, vendor=vslug, limit=5) if vslug in self._vendor_slugs() else []
            return ("slug", [], lines, "vendor_page") if lines else None
        tail = segs[1]
        m = re.search(r"(?:^|-)(\d{4,})$", tail)  # offer ids have 4+ digits; «…-professional-11» is a version
        if m:
            o = self.get_offer(m.group(1))
            # wave 10, item 4: «…-2024/» of a family page is a year, not offer 2024 (a SQL Server licence): a number
            # that looks like a year counts as an offer id only when that offer's own URL is this page
            year = bool(re.fullmatch(r"(?:19|20)\d\d", m.group(1)))
            if o and (o.url.lower().find("/" + vslug + "/") >= 0) and (not year or _norm_url(o.url) == _norm_url(c)):
                return "url", [o], [], "offer_id_in_url"
            if year:
                m = None  # the year stays a part of the page slug
        code = tail[:m.start()] if m else tail
        if not code:
            return None
        offers = self._offers_where("url_code=? AND vendor_slug=?", (code, vslug))
        if not offers and re.search(r"[a-z][0-9]|[0-9][a-z]|[0-9]-[a-z]|[a-z]-[0-9]", code):
            ids = self._codes().get(_squash(code), [])
            offers = [o for o in (self.get_offer(i) for i in ids[:10]) if o and o.url.lower().find("/" + vslug + "/") >= 0]
            if not offers and len(_squash(code)) >= 8:
                fz = self._fuzzy_article(code)
                if fz and fz[2]:
                    offers = [o for o in (self.get_offer(i) for i in fz[1][:10]) if o and f"/{vslug}/" in o.url.lower()]
                    if offers:
                        return "slug", offers, [], "fuzzy"
        if offers:
            return "slug", offers, [], "article_in_slug"
        lines = self._slug_lines(vslug, code)
        if lines:
            return "slug", [], lines, "slug_words"
        return None

    def _slug_fallback(self, rows: list, core: list[str], brand_forms: set[str], article_like: bool,
                       limit: int) -> list[LineHit]:
        """No vendor title scores: (1) vendor lines whose title holds every product word of the slug («microsoft/azure»),
        fewest other words first; (2) a small vendor's page named by its brand («severcart/severcart-tip-litsenzii-…»):
        the lines whose title is the brand; (3) another vendor's product with every slug word in the title
        («kripto-pro/kriptoarm-gost» -> Digt КриптоАРМ ГОСТ). An article-like slug (hardware codes) gets no (3)."""
        def tt(title: str) -> list[str]:
            return [t for t in tokens(title.lower()) if t not in _SLUG_STOP and t not in STOP_TITLE and not (_forms(t) & brand_forms)]

        full = [(len(tt(r[1])), r) for r in rows if core and all(any(_tok_match(c, t) for t in tt(r[1])) for c in core)]
        if full:
            full.sort(key=lambda x: (x[0], -x[1][6]))
            return [self._line_hit(r, 0.4) for _, r in full[:limit]]
        if 0 < len(rows) <= 3:
            bare = [r for r in rows if not tt(r[1])]
            if bare:
                return [self._line_hit(r, 0.3) for r in bare[:limit]]
        if article_like or len(core) < 2:
            return []  # one word («ocr», «repairit») is too weak to name another vendor's product
        hits = self.search_lines(" ".join(core), limit=8, retry=False)
        return [h for h in hits if all(_forms(c) & {f for t in tokens(h.title.lower()) for f in _forms(t)} for c in core)][:limit]

    def _slug_lines(self, vslug: str, code: str, limit: int = 3) -> list[LineHit]:
        """Lines named by the words of a page slug («kaspersky-endpoint-security-dlya-biznesa-rasshirennyiy»).
        Score = weight of the slug words that the title holds minus the weight of the title words that the slug
        lacks; generic words (server, email, бизнеса) weigh 0.3, version numbers of the title 0.2, the brand 0. A line
        with only renewal, upgrade or support offers loses 0.5. When no vendor line matches a product word, the words
        are searched in the whole catalog («kripto-pro/kriptoarm-gost» is a page of the Digt product)."""
        from .ingest import _FAMILY_DROP

        words = re.sub(r"[-_]+", " ", code)
        article_like = bool(re.search(r"[a-z][0-9]|[0-9][a-z]|\d{5,}", code)) or bool(re.fullmatch(r"[0-9-]+", code))
        stoks = [t for t in tokens(words) if t not in _SLUG_STOP and not re.fullmatch(r"\d{4,}", t)]
        if not stoks:
            return []
        con = self._con()
        cols = ", ".join("l." + c.strip() for c in _LINE_COLS.split(","))
        rows = con.execute(f"SELECT {cols} FROM lines l WHERE l.vendor_slug=?", (vslug,)).fetchall()
        # The vendor slug words are the brand («kripto-pro» = КриптоПро). The vendor name is not: «MDaemon
        # Technologies» sells «MDaemon», and that word names the product.
        brand = set(tokens(vslug.replace("-", " "))) | {vslug.replace("-", "")}
        if rows:  # vendor name words that the slug does not use («Группа Астра» on «astralinux/rubackup-oneclick»)
            from .names import vendor_brand

            sforms = {f for t in stoks for f in _forms(t)}
            brand |= {t for t in tokens(vendor_brand(rows[0][2]).lower()) if not (_forms(t) & sforms)}
        brand_forms = {f for b in brand for f in _forms(b)}
        core = [t for t in stoks if not (_forms(t) & brand_forms)]
        if not core:  # «anydesk/anydesk»: the page names the brand itself, the brand word is the product word
            if article_like:
                return []
            core, brand_forms = stoks, set()
        # «server» names a product («Альт Сервер»); mail words and licence words do not («MDaemon Email Server»)
        weak = (set(_FAMILY_DROP) - {"server", "сервер"}) | set(GENERIC) | {"бизнес", "business", "biznesa"}

        def w(t: str) -> float:
            return 0.3 if (t in weak or cyr2lat(t) in weak or lat2cyr(t) in weak) else 1.0

        def score(title: str) -> float:
            # lowercase first: a slug joins camel words («redcheck» = «RedCheck», «kriptopro» = «КриптоПро»)
            tt = [t for t in tokens(title.lower()) if t not in _SLUG_STOP and t not in STOP_TITLE and not (_forms(t) & brand_forms)]
            got = sum(w(t) for t in core if any(_tok_match(t, x) for x in tt))
            miss = sum(0.2 if _VERSION.fullmatch(x) else w(x) for x in tt if not any(_tok_match(x, t) for t in stoks))
            sv = {t for t in core if re.fullmatch(r"\d{1,3}(?:\.\d+)?", t)}
            tv = {x for x in tt if re.fullmatch(r"\d{1,3}(?:\.\d+)?", x)}
            if sv and tv and not any(_ver_eq(a, b) for a in sv for b in tv):
                miss += 0.5  # «windows-professional-11» is not «Windows 10 Pro»; the product word still weighs more
            return got - miss

        scored = []
        for r in rows:
            sc = score(r[1])
            if sc <= 0:
                continue
            if not con.execute("SELECT 1 FROM offers WHERE line_id=? AND license_kind IN ('new','subscription','other') LIMIT 1",
                               (r[0],)).fetchone():
                sc -= 0.5
            scored.append((sc + 0.01 * (r[6] > 0), r))
        strong = [x for x in scored if x[0] >= 0.5]
        if not strong:
            return self._slug_fallback(rows, core, brand_forms, article_like, limit)
        def version(title: str) -> float:  # a page with no version = the newest version of the product
            v = [t for t in tokens(title) if re.fullmatch(r"\d+\.\d+", t)]
            return max((float(x) for x in v), default=0.0)

        strong.sort(key=lambda x: (-round(x[0], 2), -version(x[1][1]), -x[1][6]))
        return [self._line_hit(r, sc) for sc, r in strong[:limit]]

    def line_offers(self, line_id: str) -> list[Offer]:
        """Every offer of one line (wave 10: a list row picks the offer whose name holds its edition words)."""
        return self._offers_of(line_id)

    def line_variants(self, line_id: str, family: bool = True, **slots) -> VariantMatrix:
        return _line_variants(self, line_id, family=family, **slots)

    def _unit_gate(self, res: PickResult, quantity: int | None, quantity_unit: str | None) -> PickResult:
        """Licence unit check (item 9): when one шт. counts an administrator seat or a session (or the unit is unknown
        and the client counted another unit), the client's number of PCs or people is not the quantity: no total,
        status ambiguous, split_slot «unit_count», candidates = the price of ONE unit, unit_question to ask."""
        from .units import ASK_UNITS, SERVER_SIDE_UNITS, UNIT_QUESTION, same_unit, unit_from_text
        from .variants import priced

        o = res.offer
        if o is None:
            return res
        res.unit_kind, res.unit_label = o.unit_kind, o.unit_label
        if not quantity or int(quantity) <= 1 or res.status not in ("exact", "no_price"):
            return res
        want = unit_from_text(quantity_unit) if quantity_unit else None
        if quantity_unit and re.match(r"\s*(?:сервер|server)", quantity_unit, re.I):
            want = "server"
        if want and same_unit(want, o.unit_kind):
            return res
        if (o.unit_kind in SERVER_SIDE_UNITS and quantity_unit
                and re.match(r"\s*(?:шт|штук|экз|комплект|копи|pcs)", quantity_unit, re.I)):
            return res  # «Windows Server 2022 Standard — 4 шт»: the client counts the licences themselves
        # wave 11 (records 102605, «Notion на 20 человек»): a server, core or site licence never takes a count of
        # people, computers or «клиентских лицензий» as its quantity; only the client's count of THAT unit passes
        block = o.unit_kind in ASK_UNITS or (o.unit_kind == "unknown" and want is not None) or \
            o.unit_kind in SERVER_SIDE_UNITS
        if not block:
            return res
        one = priced(o, 1, 1 if o.unit_kind != "unknown" else None)
        one.unit_kind, one.unit_label = o.unit_kind, o.unit_label
        q = UNIT_QUESTION.get(o.unit_kind, UNIT_QUESTION["unknown"])
        said = f"{quantity} {quantity_unit}" if quantity_unit else str(quantity)
        return PickResult(status="ambiguous", line_id=res.line_id, quantity=None, price_unit=o.price_unit,
                          split_slot="unit_count", split_values=[], candidates=[one], open_slots=["unit_count"],
                          unit_kind=o.unit_kind, unit_label=o.unit_label, needs_unit_count=True, unit_question=q,
                          explain=(f"Лицензия «{o.display_name}» считается на: {o.unit_label}. Число {said} — это "
                                   f"другая единица, умножать на него нельзя. Цена за 1 шт.: {o.price} руб. {q}"))

    def pick_offer(self, line_id: str, *, quantity: int | None = None, family: bool = True,
                   platform: list[str] | None = None, quantity_unit: str | None = None, **slots) -> PickResult:
        """See variants.pick_offer. quantity_unit = the client's word for what the quantity counts («ПК»,
        «пользователей», «администраторов»): a licence of another unit gets no total (see _unit_gate)."""
        return self._unit_gate(self._pick_offer_raw(line_id, quantity=quantity, family=family, platform=platform,
                                                    **slots), quantity, quantity_unit)

    def _pick_offer_raw(self, line_id: str, *, quantity: int | None = None, family: bool = True,
                        platform: list[str] | None = None, **slots) -> PickResult:
        """See variants.pick_offer. When the client names no licence kind and the line has no priced new licence
        (only legalization, renewal, support, or no price), nearest["newer_lines"] names the nearest priced new
        version of the same product and the explain says it («новая версия того же продукта»)."""
        res = _pick_offer(self, line_id, quantity=quantity, family=family, platform=platform, **slots)
        line = self.get_line(line_id)
        if line is None or slots.get("license_kind") or line.n_priced_new > 0:
            return res
        newer = self.newer_priced(line_id, limit=2)
        if newer:
            res.nearest["newer_lines"] = [h.title for h in newer]
            res.nearest["newer_line_ids"] = [h.line_id for h in newer]
            n = newer[0]
            res.explain = (f"{res.explain} Новой лицензии «{line.title}» с ценой в каталоге нет. Новая версия того же "
                           f"продукта: «{n.title}», от {n.price_min} руб.").strip()
        return res

    def price_offer(self, offer_id: str, quantity: int | None = None, quantity_unit: str | None = None) -> PickResult:
        """Price ONE exact offer for a quantity OF ITS LICENCE UNIT (Offer.unit_kind). Status exact | no_price |
        no_match | quantity_out_of_band (nearest = offers of the same line and slots whose band holds the quantity) |
        ambiguous with split_slot «unit_count» (needs_unit_count: the quantity counts another unit, see _unit_gate)."""
        return self._unit_gate(_price_offer(self, str(offer_id), quantity), quantity, quantity_unit)

    def family_lines(self, line_id: str) -> list[LineHit]:
        """The line and its sibling lines of the same product family («MDaemon» + «MDaemon Messaging Server»)."""
        line = self.get_line(line_id)
        if not line:
            return []
        rows = self._con().execute(f"SELECT {_LINE_COLS} FROM lines WHERE family_id=? ORDER BY n_priced DESC, n_offers DESC",
                                   (line.family_id,)).fetchall()
        return [self._line_hit(r) for r in rows]

    def family_variants(self, family_or_line_id: str, **slots) -> VariantMatrix:
        """Variant matrix over ALL offers of a family (family_id or any line_id of it); line = the biggest line,
        lines_used = the lines that still hold offers after the slots."""
        from .variants import ASK_ORDER, _by_quantity, _open_dims, _rank, fitting_lines, pool_offers, product_siblings, raised

        con = self._con()
        fam = family_or_line_id
        r = con.execute("SELECT family_id FROM lines WHERE line_id=?", (fam,)).fetchone()
        if r:  # a line id: the line and the lines of the SAME product (not «… для почтовых серверов» for «… для шлюзов»)
            lids = [fam, *product_siblings(self, fam, {"edition": "*"})]
        else:
            lids = [x[0] for x in con.execute("SELECT line_id FROM lines WHERE family_id=? ORDER BY n_offers DESC", (fam,))]
        if not lids:
            raise KeyError(family_or_line_id)
        offers = pool_offers(self, lids)
        rem, failed, fval, fvals = _apply_slots(offers, slots)
        q = slots.get("quantity")
        nearest = {failed: fvals} if failed else {}
        if not failed and q:
            sel, fits, _ = _by_quantity(rem, int(q))
            if not sel or raised(fits, sel, int(q)):
                head = self.get_line(lids[0])
                alt = fitting_lines(self, head.vendor, int(q), exclude=lids[0], category_id=head.category_id)
                alt = [a for a in alt if a[0] not in lids]
                nearest["band"] = _distinct(rem, "band")
                if alt:
                    nearest["lines"] = [t for _, t, _ in alt]
                    nearest["line_ids"] = [lid for lid, _, _ in alt]
            rem = sel or rem
        used = list(dict.fromkeys(o.line_id for o in rem))
        return VariantMatrix(line=self.get_line(used[0] if used else lids[0]),
                             dimensions={d: _distinct(rem, d) for d in ASK_ORDER},
                             open_slots=[] if failed else _open_dims(rem),
                             offers=sorted(rem, key=_rank, reverse=True)[:12] if len(rem) <= 40 else [],
                             n_offers=len(rem), n_priced=sum(1 for o in rem if o.price is not None),
                             status="no_match" if failed else "ok", nearest=nearest,
                             lines_used=used)

    def auto_pick(self, line_id: str, quantity: int | None, platform: list[str] | None = None, **slots) -> PickResult:
        """pick_offer with the standard defaults (new licence, 12 months, commercial), each one added only
        while offers still match. An ambiguous rest is closed by the default value of the split slot, else by
        the cheapest priced candidate; explain says which choice the catalog made."""
        rem, _ = platform_filter(self._offers_of(line_id), platform)
        rem = rem or self._offers_of(line_id)
        s = dict(slots)
        rem, failed, _, _ = _apply_slots(rem, s)
        if failed:
            return self.pick_offer(line_id, quantity=quantity, family=False, platform=platform, **slots)
        rem, _ = soft_defaults(rem, s)  # defaults below must match a commercial, non-renewal offer
        for k, v in DEFAULTS.items():
            if s.get(k) is not None or k == "org_type":
                continue  # org_type: pick_offer drops academic, government, NGO and home offers, keeps unknown ones
            nxt = [o for o in rem if _match(o, k, _norm_slot(k, v))]
            if nxt:
                s[k], rem = v, nxt
        res = self.pick_offer(line_id, quantity=quantity, family=False, platform=platform, **s)
        for _ in range(4):
            if res.status != "ambiguous" or not res.candidates:
                break
            ok = [c for c in res.candidates if c.status == "exact"] or res.candidates
            best = min(ok, key=lambda c: (c.total is None, c.total or 0))
            dim = res.split_slot
            if dim and dim != "variant" and dim != "band":
                val = getattr(best.offer, dim, None)
                res2 = self.pick_offer(line_id, quantity=quantity, family=False, platform=platform, **{**s, dim: val})
                if res2.status in ("exact", "no_price"):
                    res2.explain = f"Выбран самый доступный вариант ({dim}: {val}). {res2.explain}"
                    return res2
                if res2.status == "ambiguous" and res2.split_slot != dim:
                    s[dim] = val
                    res = res2
                    continue
            best.explain = f"Выбран самый доступный вариант из {len(res.candidates)}. {best.explain}"
            return best
        return res

    def need_variants(self, category_ids: list[int], quantity: int | None = None, n: int = 2,
                      text: str | None = None, hints: list[str] | None = None, need_id: str | None = None,
                      must_cover: list[str] | None = None, platform: list[str] | None = None, **slots) -> list[PickResult]:
        """n proposals that FIT what the client said (wave 7, on top of _need_variants_core):
        - a seat range in the text («130-150 компьютеров») is priced for its upper bound, and explain says so;
        - licence kind = the client's (default new), term = the client's (default 1 year; perpetual and unknown pass),
          organisation type fits the client: a school or university gets educational licences first and commercial
          ones where a vendor has none; a commercial company never gets an academic, state or NGO licence;
        - band: the offer holds the quantity (checked by the core);
        - client_type («Физлицо» / «Юрлицо», slot): offers whose «Пользователь» param excludes the client are skipped;
        - must_cover: a variant that misses a need is not a variant; when only one product covers all, the second
          variant is a bundle of 2 lines that cover the rest (bundle = the items, total = the sum), else
          only_one_covers=True on the single variant;
        - nothing fits: the nearest offers come back with mismatch (the list of what does not fit), never silently."""
        from .variants import _norm_slot

        notes = []
        rng = _RANGE.search(text or "")
        if rng:
            lo, hi = int(rng.group(1)), int(rng.group(2))
            if lo < hi and (quantity is None or int(quantity) in (lo, hi)):
                quantity = hi
                notes.append(f"Клиент назвал диапазон {lo}-{hi}: цена на верхнюю границу, {hi}.")
        edu = bool(_EDU.search(" ".join([text or "", *(hints or [])]))) or _norm_slot("org_type", slots.get("org_type")) == "academic"
        org = _norm_slot("org_type", slots.get("org_type"))
        if _CONSOLE.search(text or "") and not any(_CONSOLE.search(h or "") for h in hints or []):
            hints = [*(hints or []), "центр управления"]  # «с центром управления»: lines that name the console first
        kw = dict(text=text, hints=hints, need_id=need_id, must_cover=must_cover, platform=platform)
        base = {k: v for k, v in slots.items() if k != "org_type"}
        runs = []
        if edu:
            runs.append(self._need_variants_core(category_ids, quantity, n + 3, **kw, **base, org_type="academic"))
            runs.append(self._need_variants_core(category_ids, quantity, n + 3, **kw, **base))
        elif org in ("government", "nonprofit"):
            runs.append(self._need_variants_core(category_ids, quantity, n + 3, **kw, **slots))
            runs.append(self._need_variants_core(category_ids, quantity, n + 3, **kw, **base))
        else:
            runs.append(self._need_variants_core(category_ids, quantity, n + 3, **kw, **slots))
        want_kind = _norm_slot("license_kind", slots.get("license_kind")) or "new"
        want_term = _norm_slot("term_months", slots.get("term_months"))
        from .variants import client_type as _ct

        ct = _ct(slots.get("client_type"))
        ok, near, seen = [], [], set()
        for res in [r for run in runs for r in run]:
            if res.offer is None or res.offer.id in seen:
                continue
            seen.add(res.offer.id)
            res.mismatch = _mismatch(res, want_kind, want_term, edu, org, quantity, ct)
            (near if res.mismatch or res.status != "exact" else ok).append(res)
        # batch 2, F: at the same price a bundle WITH the management console goes before the one without
        def _con(r: PickResult) -> bool:
            return bool(_CONSOLE.search(f"{r.offer.name} {self._title_of(r.offer.line_id)}"))
        for i in range(len(ok)):
            for j in range(i + 1, len(ok)):
                a_, b_ = ok[i], ok[j]
                if (a_.offer.vendor == b_.offer.vendor and a_.total is not None and b_.total is not None
                        and abs(a_.total - b_.total) <= Decimal("0.01") * max(a_.total, b_.total, Decimal(1))
                        and _con(b_) and not _con(a_)):
                    ok[i], ok[j] = b_, a_
        keyed = any(r.covers_needs or r.missing_needs for r in ok + near)
        out: list[PickResult] = []
        vendors: set[str] = set()
        full = [r for r in ok if not r.missing_needs]
        for r in (full if keyed else ok):
            if len(out) >= n:
                break
            if r.offer.vendor not in vendors:
                vendors.add(r.offer.vendor)
                out.append(r)
        for r in (full if keyed else ok):  # one vendor only: another tier
            if len(out) >= n:
                break
            if r not in out and r.total is not None and all(
                    x.total and abs(r.total - x.total) >= Decimal("0.15") * max(r.total, x.total) for x in out):
                out.append(r)
        if keyed and len(out) < n:
            part = [r for r in ok if r.missing_needs]
            pair = _bundle(part, out)
            if pair is not None:
                out.append(pair)
            elif out:
                out[0].only_one_covers = True
                out[0].explain = (out[0].explain + " Только один продукт в каталоге покрывает все задачи клиента: "
                                  + ", ".join(out[0].covers_needs) + ".").strip()
            elif part:
                out = part[:n]  # nothing covers everything: partial variants, each says what it misses
        if not out:
            out = near[:n]
            for r in out:
                if r.mismatch:
                    r.explain = (r.explain + " Не совпадает с запросом: " + "; ".join(r.mismatch) + ".").strip()
        for r in out:
            if notes:
                r.explain = (" ".join(notes) + " " + r.explain).strip()
        return [self._with_console(r, quantity, _con) for r in out]

    def _with_console(self, r: PickResult, quantity: int | None, has_console) -> PickResult:
        """The same bundle of the same vendor WITH the management console at the same price and term, when the feed
        has one (Dr.Web «Комплексная защита + Центр управления» = «… без компонентов»): batch 2, F."""
        o = r.offer
        if o is None or r.total is None or has_console(r) or o.price is None:
            return r
        size = re.search(r"на\s+(\d+)\s+\w+\s*$", o.name or "")
        rows = self._con().execute(
            "SELECT id, name FROM offers WHERE vendor=? AND price=? AND id<>? AND license_kind=? "
            "AND coalesce(term_months,-1)=coalesce(?,-1) AND (name LIKE '%Центр управления%' OR name LIKE '%центр управления%')"
            " LIMIT 5", (o.vendor, str(o.price), o.id, o.license_kind, o.term_months)).fetchall()
        for oid, name in rows:
            if size and not re.search(r"на\s+" + size.group(1) + r"\s+\w+\s*$", name or ""):
                continue
            pr = self.price_offer(str(oid), quantity)
            if pr.status == "exact" and pr.total == r.total and pr.offer is not None:
                return r.model_copy(update={"offer": pr.offer, "line_id": pr.offer.line_id})
        return r

    def _need_variants_core(self, category_ids: list[int], quantity: int | None = None, n: int = 2,
                            text: str | None = None, hints: list[str] | None = None, need_id: str | None = None,
                            must_cover: list[str] | None = None, platform: list[str] | None = None,
                            **slots) -> list[PickResult]:
        """n proposals for a need, each priced for the quantity with the default purchase (new licence, 12 months,
        commercial). Rules:
        - lines come from the need's categories plus its preferred_lines (needs.yaml); rank = hint match, then the
          preferred order, then the number of priced offers;
        - hints = words from the client's answers («Exchange», «Linux», «файловые серверы»): lines whose title,
          aliases or offer names match rank first; text (the client's request) also counts as hints;
        - when the client counts people or workplaces (text/hints, or a need with count: seats): only seat- or
          node-licensed offers whose band or pack covers the quantity with no minimum raise; no offers per server,
          processor, installation or storage unit; no support-only, upgrade, cross-grade or renewal offers;
        - the n variants differ by vendor; when one vendor is the only one with prices, by tier with a real price
          gap (>= 15 %);
        - nothing priced: no_price results of the best lines, so the agent says it and hands off;
        - must_cover = the client's needs (need ids or words: «почта», «файлы», «рабочие станции»): lines whose own
          title covers ALL of them (a suite: Dr.Web «Комплексная защита», Kaspersky Total Security для бизнеса) come
          first; each result has covers_needs and missing_needs (the client's words), so the agent says honestly
          what a variant does not cover. Partial variants fill the list only when fewer than n suites are priced;
        - platform = the client's platform words («Exchange», «Windows», «Linux», «Astra»): a line or offer whose
          platforms are known and none is hinted is never proposed (no Linux mail server for an Exchange shop);
          lines that name the hinted platform first, then lines with no platform data (offer.platform_unknown)."""
        from .needs import cover_keys, cover_need_ids, covers, hint_stems, load_needs, needs_for, text_cover
        from .variants import NOT_DEFAULT_KINDS, SERVER_BASIS as _SERVER_BASIS, fit, seats_per_unit

        needs = needs_for(category_ids or [], text, need_id)
        if must_cover is None and len(text_cover(text)) >= 2:  # the text itself names several needs
            must_cover = text_cover(text)
            # wave 21 (R07 D4): «рабочие компьютеры … без своего сервера» of a remote access call is no protection
            # need: the derived cover needs join only a call whose categories they share
            prot = {c for nd in load_needs() if nd["id"] in cover_need_ids([k for k, _ in cover_keys(must_cover)])
                    for c in nd["category_ids"]}
            if category_ids and not prot & set(category_ids) and not any(
                    nd["id"] in ("mail_server",) for nd in needs):
                must_cover = None
        keys = cover_keys(list(must_cover or []))
        if keys:
            have = {nd["id"] for nd in needs}
            needs += [nd for nd in load_needs() if nd["id"] in cover_need_ids([k for k, _ in keys]) and nd["id"] not in have]
        cats = list(dict.fromkeys([*(category_ids or []), *(() if category_ids else (c for nd in needs for c in nd["category_ids"]))]))
        if not cats:
            return []
        # Lines preferred by several matched needs («почту и файлы»: mail AND endpoint) first, then by position.
        pos: dict[str, float] = {}
        for k, nd in enumerate(needs):
            for i, x in enumerate(nd.get("preferred_lines", [])):
                pos[x] = pos.get(x, 0.0) - 100.0 + i + 0.5 * k
        preferred = sorted(pos, key=lambda x: pos[x])
        groups = hint_stems(list(hints or []))
        text_groups = hint_stems([text]) if text else []
        if platform is None and hints:  # «Exchange», «Windows» in the client's answers are platform words too
            platform = [h for h in hints if platform_hint([h])] or None
        want_pl = platform_hint(platform)
        people = bool(_PEOPLE.search(" ".join([text or "", *(hints or [])]))) or (
            bool(quantity) and any(nd.get("count") == "seats" for nd in needs))
        con = self._con()
        cols = ", ".join("l." + c.strip() for c in _LINE_COLS.split(","))
        rows = con.execute(
            f"SELECT DISTINCT {cols}, l.boost, l.aliases FROM lines l LEFT JOIN line_categories lc ON lc.line_id=l.line_id "
            f"WHERE (lc.category_id IN ({','.join('?' * len(cats))}) OR l.line_id IN ({','.join('?' * len(preferred)) or 'NULL'})) "
            f"AND l.n_priced>0",
            [int(c) for c in cats] + preferred).fetchall()

        def matches(r, grp: list[str]) -> bool:
            hay = " ".join(tokens(r[1] + " " + (r[_NL + 1] or "")))
            return any(st in hay for st in grp)

        def score(r) -> float:
            sc = 0.0
            hit = sum(1 for g in groups if matches(r, g))
            sc += 60.0 * hit + 8.0 * sum(1 for g in text_groups if matches(r, g))
            if r[0] in preferred:
                sc += 40.0 - 3.0 * preferred.index(r[0])
            elif _NICHE.search(r[1]) and not hit:
                sc -= 6.0
            if people and _SERVER_BASIS.search(r[1]):
                sc -= 100.0
            if keys:
                nc = sum(1 for k, _ in keys if covers(k, r[1]))
                sc += 50.0 * nc + (100.0 if nc == len(keys) else 0.0)
                if any(k == "files" for k, _ in keys) and _GATEWAY.search(r[1]):
                    sc -= 60.0  # files on workstations: an endpoint product, not a mail or internet gateway
            if want_pl:
                pf = platform_fit(self._line_extra(r[0])[2], want_pl)
                sc += -1000.0 if pf == 0 else (30.0 if pf == 2 else 0.0)
                if any(w.lower() in r[1].lower() for w in want_pl if w not in ("Windows", "Linux")):
                    sc += 40.0  # the title names the hinted product platform («… для Microsoft Exchange»)
            return sc + r[_NL] + 0.5 * _known_bonus(r[1], r[2])

        def seat_ok(res: PickResult) -> bool:
            o = res.offer
            from .variants import client_type as _ct

            ct = _ct(slots.get("client_type"))
            if ct and o.client_types and ct not in o.client_types:
                return False
            if o.license_kind in NOT_DEFAULT_KINDS and not slots.get("license_kind"):
                return False
            if not people:
                return True
            if _PC.search(text or "") and re.search(r"мобильн|mobile", o.name, re.I) and not re.search(r"\bпк\b|компьютер", o.name, re.I):
                return False  # the client counts computers: a mobile-only licence does not serve them
            if _SERVER_BASIS.search(o.name) or _SERVER_BASIS.search(o.display_name):
                return False
            if seats_per_unit(o) is None and not _SEAT_BASIS.search(o.name + " " + (o.description or "")):
                return False
            return not quantity or (fit(o, int(quantity)) is not None and (res.covers or 0) >= int(quantity))

        ranked = sorted(rows, key=lambda r: -score(r))
        good: list[tuple[PickResult, tuple]] = []
        for r in ranked[:40]:
            if want_pl and platform_fit(self._line_extra(r[0])[2], want_pl) == 0:
                continue
            res = self.auto_pick(r[0], quantity, platform=platform, **{k: v for k, v in slots.items() if k != "client_type"})
            if res.status == "ambiguous" and res.split_slot == "unit_count" and res.candidates:
                # a licence per administrator or session: the price of ONE unit, flagged; never × the client's PCs
                one = res.candidates[0]
                one.needs_unit_count, one.unit_question = True, res.unit_question
                one.explain = res.explain
                if one.status == "exact":
                    good.append((one, r))
                continue
            if res.status != "exact" or not seat_ok(res):
                continue
            if want_pl and platform_fit(res.offer.platforms, want_pl) == 0:
                continue
            if quantity and res.covers and res.covers > max(2 * quantity, quantity + 20):
                continue  # a pack far above the need («на 1000» for 50 seats) is not a proposal
            why = []
            hit = [hints[i] for i, g in enumerate(groups) if matches(r, g)] if hints else []
            if hit:
                why.append(f"подходит под ваши условия: {', '.join(hit)}")
            owner = next((nd for nd in needs if r[0] in nd.get("preferred_lines", [])), None)
            if owner:
                why.append(f"частый выбор для задачи «{owner['title']}»")
            if keys:
                res.covers_needs = [w for k, w in keys if covers(k, r[1])]
                res.missing_needs = [w for k, w in keys if not covers(k, r[1])]
                why.append("покрывает: " + ", ".join(res.covers_needs) if res.covers_needs else "")
                if res.missing_needs:
                    why.append("не покрывает: " + ", ".join(res.missing_needs))
                why = [x for x in why if x]
            if why:
                res.explain = (res.explain + " Почему: " + "; ".join(why) + ".").strip()
            good.append((res, r))
            full = {x[1][2] for x in good if not x[0].missing_needs}
            if (len(full) if keys else len({x[1][2] for x in good})) >= n and len(good) >= n + 2:
                break
        if keys:  # suites that cover every need first (stable: rank order inside each group)
            good.sort(key=lambda x: len(x[0].missing_needs))
        out: list[PickResult] = []
        vendors: set[str] = set()
        for res, r in good:
            if len(out) >= n:
                break
            if r[2] not in vendors:
                vendors.add(r[2])
                out.append(res)
        for res, r in good:  # one vendor only: a second tier with a real price gap
            if len(out) >= n:
                break
            if res in out or res.total is None:
                continue
            if all(x.total and abs(res.total - x.total) >= Decimal("0.15") * max(res.total, x.total) for x in out):
                res.explain = "Другой уровень того же производителя. " + res.explain
                out.append(res)
        if out:
            return out
        # nothing priced fits: name the best lines with no price (the agent hands off to a manager)
        rows = con.execute(
            f"SELECT DISTINCT {cols}, l.boost, l.aliases FROM lines l JOIN line_categories lc ON lc.line_id=l.line_id "
            f"WHERE lc.category_id IN ({','.join('?' * len(cats))}) ORDER BY l.boost DESC LIMIT 60",
            [int(c) for c in cats]).fetchall()
        rows.sort(key=lambda r: -(score(r) + 3.0 * _known_bonus(r[1], r[2])))
        none: list[PickResult] = []
        seen: set[str] = set()
        for r in rows:
            if r[2] in seen or (people and _SERVER_BASIS.search(r[1])):
                continue
            seen.add(r[2])
            offs = self._offers_of(r[0])
            if not offs:
                continue
            wk = slots.get("license_kind") or "new"
            wt = slots.get("term_months")
            offs.sort(key=lambda o: (o.license_kind != wk and not (wk == "new" and o.license_kind in ("subscription", "other")),
                                     wt is not None and o.term_months != wt, o.term_months not in (12, 0, None),
                                     not (quantity and fit(o, int(quantity))), o.org_type in ("academic", "government")))
            none.append(PickResult(status="no_price", offer=offs[0], line_id=r[0], quantity=quantity,
                                   price_unit=offs[0].price_unit,
                                   explain=(f"«{r[1]}»: в каталоге есть, но цены в фиде нет (цена по запросу у менеджера). "
                                            "Позиций с ценой под эту задачу в фиде нет.")))
            if len(none) >= n:
                break
        return none

    def analogs(self, line_id: str, *, russian_only: bool = False, limit: int = 5, quantity: int | None = None,
                license_kind: str | None = None) -> list[LineHit]:
        """Lines of the same functional class (office suite for an office suite, mail server for a mail server),
        from the line's own categories and the categories of its needs. Known suites rank first. Lines with no
        price stay in the list (n_priced=0: «есть, цена по запросу»). At most 2 lines per vendor.
        Price (price_min, offer_for_quantity for quantity) comes only from offers a NEW buyer can buy, unless
        license_kind is given. A line that sells only renewals or support ranks after the others, with
        n_priced_new=0 and note «только продление/техподдержка»."""
        from .needs import related_categories

        line = self.get_line(line_id)
        if not line:
            return []
        con = self._con()
        own_aliases = (con.execute("SELECT aliases FROM lines WHERE line_id=?", (line_id,)).fetchone() or [""])[0] or ""
        classes = _classes(line.title + " " + own_aliases + " " + line.category_path.split(" / ")[-1])
        own = [r[0] for r in con.execute("SELECT category_id FROM line_categories WHERE line_id=?", (line_id,))]
        cats = list(dict.fromkeys(own + related_categories(own)))
        if not cats:
            return []
        cols = ", ".join("l." + c.strip() for c in _LINE_COLS.split(","))
        sql = (f"SELECT DISTINCT {cols}, l.boost, l.aliases, lc.category_id FROM lines l JOIN line_categories lc ON lc.line_id=l.line_id "
               f"WHERE lc.category_id IN ({','.join('?' * len(cats))}) AND l.vendor<>?")
        args: list = [*cats, line.vendor]
        if russian_only:
            sql += " AND l.is_russian=1"
        best: dict[str, tuple[float, tuple]] = {}
        for r in con.execute(sql, args):
            cl = _classes(r[1] + " " + (r[_NL + 1] or ""))
            if classes and not (cl & classes):
                continue
            s = r[_NL] + 6.0 * len(cl & classes) + 2.0 * _known_bonus(r[1], r[2]) + (2.0 if r[_NL + 2] in own else 0.0)
            if r[0] not in best or s > best[r[0]][0]:
                best[r[0]] = (s, r)
        out, per_vendor = [], {}
        for s, r in sorted(best.values(), key=lambda x: -x[0]):
            if per_vendor.get(r[2], 0) >= 2:
                continue
            per_vendor[r[2]] = per_vendor.get(r[2], 0) + 1
            h = self._line_hit(r[:_NL], s)
            if h.n_priced and not h.n_priced_new and not license_kind:
                h.note = "только продление/техподдержка"
            out.append(h)
            if len(out) >= 3 * limit:
                break
        out.sort(key=lambda h: h.n_priced > 0 and h.n_priced_new == 0 and not license_kind)  # stable
        out = out[:limit]
        self._price_new(out, quantity, license_kind)
        return out

    def similar(self, line_or_text: str, limit: int = 5, *, quantity: int | None = None,
                license_kind: str | None = None, platform: list[str] | None = None) -> list[LineHit]:
        """Lines «близкие по смыслу» to a line id or to a product the client named that does not exist as named
        («MDaemon Standard», «Kaspersky Total Fortress»). Tiers, each priced first:
        1. the same product line or family: sibling lines and editions («та же линейка, другая редакция»);
        2. the same vendor, the same level-3 product name or category with shared name words («тот же вендор, тот же класс»);
        3. other vendors of the same level-3 product name, or of the same level-2 category with shared name words
           («другой вендор, тот же класс»).
        Inside a tier: lines with a priced new 12-month (or perpetual) offer first, then title words shared with the
        request, then the number of priced offers. For a text, the line that the text names best is in tier 1 too.
        Every hit has why and in_stock (price presence)."""
        from .variants import edition_lines, product_siblings

        con = self._con()
        anchor = self.get_line(line_or_text)
        qt: list[str] = []
        exclude: set[str] = set()
        if anchor:
            exclude.add(anchor.line_id)
            qt = [t for t in tokens(anchor.title) if t not in STOP_TITLE]
        else:
            g = self.generation(line_or_text)
            gl = self.get_line(g["anchor"]) if g and g["anchor"] else None
            anchor, qt = (gl, query_tokens(line_or_text)) if gl else self._similar_anchor(line_or_text)
            if anchor is None:
                return []
        cols = ", ".join("l." + c.strip() for c in _LINE_COLS.split(","))
        seen = set(exclude)
        out: list[LineHit] = []
        # A named generation with no priced new licence: the nearest priced new version of the same product and
        # edition comes first («Windows 10 Pro» -> «Windows 11 Pro»). Nothing newer priced: only lines that hold
        # every product word of the request (no Windows 11 Pro for «Windows Server 2019 Standard»).
        gen = self.generation(line_or_text) if anchor.n_priced_new == 0 and not ASK_SPECIAL.search(line_or_text) else None
        core_only = None
        if gen:
            newer = self.newer_priced(line_or_text, limit=limit)
            for h in newer:
                h.score = round(self._similar_rank(h, qt), 3)
                seen.add(h.line_id)
                out.append(h)
            if not newer:
                core_only = gen["core"]

        def add(rows, why: str, cap: int):
            hits, ids = [], set()
            for r in rows:
                if r[0] in seen or r[0] in ids:
                    continue
                if core_only and not all(w in tokens(r[1]) for w in core_only):
                    continue
                ids.add(r[0])
                h = self._line_hit(r[:_NL])
                h.score = round(self._similar_rank(h, qt), 3)
                h.why = why
                hits.append(h)
            for h in hits:
                if h.n_priced and not h.n_priced_new and not (license_kind or ASK_SPECIAL.search(line_or_text)):
                    h.note = "только продление/техподдержка"
            # a line a new buyer can buy at a price first; renewal- or support-only lines after it
            hits.sort(key=lambda h: (h.n_priced_new == 0, h.n_priced == 0, -h.score, -h.n_priced))
            for h in hits[:cap]:
                seen.add(h.line_id)
                out.append(h)

        fam = [anchor.line_id, *product_siblings(self, anchor.line_id, {"edition": "*"}), *edition_lines(self, anchor)]
        fam += [r[0] for r in con.execute("SELECT line_id FROM lines WHERE family_id=?", (anchor.family_id,))]
        rows = [con.execute(f"SELECT {cols} FROM lines l WHERE l.line_id=?", (x,)).fetchone() for x in dict.fromkeys(fam)]
        add([r for r in rows if r], "та же линейка, другая редакция", limit - len(out))
        if len(out) < limit:
            group = self._class_group(anchor)
            same = [r for r in group if r[2] == anchor.vendor]
            add(same, "тот же вендор, тот же класс", limit - len(out))
        if len(out) < limit:
            other = [r for r in self._class_group(anchor) if r[2] != anchor.vendor]
            add(other, "другой вендор, тот же класс", limit - len(out))
        out = self._platform_order(out, platform)[:limit]
        self._price_new(out, quantity, license_kind)
        return out

    def _price_new(self, hits: list[LineHit], quantity: int | None, license_kind: str | None) -> None:
        """price_min of each hit from the offers a new buyer can buy (or of license_kind), and the quantity pick."""
        from .variants import quantity_fit

        con = self._con()
        for h in hits:
            if license_kind is None:
                pm = con.execute(
                    "SELECT min(price_num), price FROM offers WHERE line_id=? AND price IS NOT NULL AND license_kind IN "
                    "('new','subscription','other') AND coalesce(org_type,'') NOT IN ('academic','government','nonprofit') "
                    "AND name NOT LIKE '%легализац%'", (h.line_id,)).fetchone()
                h.price_min = Decimal(pm[1]) if pm and pm[0] is not None else None
            if quantity:
                ok, pick, _ = quantity_fit(self, h.line_id, int(quantity), license_kind)
                h.fits_quantity = ok
                h.price_for_quantity = pick.total if pick else None
                h.offer_for_quantity = pick.offer.id if pick else None

    # ---------- product generation (item: «windows 10 pro» -> the priced Windows 11 Pro) ----------
    def generation(self, line_or_text: str) -> dict | None:
        """The product generation a client names: {vendor, core (product words), version, anchor line_id}.
        None when the text or line title holds no version (a year 19xx/20xx, a number up to 30, or x.y)."""
        from .names import vendor_brand

        line = self.get_line(line_or_text)
        text = line.title if line else line_or_text
        toks = query_tokens(text) if not line else tokens(text)
        vers = [t for t in toks if _GEN_VERSION.fullmatch(t)]
        if not vers:
            return None
        ver = vers[0]
        words = [t for t in toks if t not in _GEN_STOP and not _VERSION.fullmatch(t) and t not in STOP_TITLE
                 and not (t.isdigit() and len(t) >= 5)]
        con = self._con()
        cols = ", ".join("l." + c.strip() for c in _LINE_COLS.split(","))
        if line:
            brand = {f for t in tokens(vendor_brand(line.vendor)) for f in _forms(t)}
            core = [w for w in words if not (_forms(w) & brand)]
            vendor = line.vendor
        else:
            cand = self._gen_lines(words, cols)
            core = [w for w in words if any(w in tokens(r[1]) for r in cand)]
            cand = [r for r in cand if all(w in tokens(r[1]) or w in tokens(r[2]) for w in core)]
            with_ver = Counter(r[2] for r in cand if _gen_ver(tokens(r[1]), ver) is not None)
            if not with_ver:
                return None
            vendor = with_ver.most_common(1)[0][0]
            brand = {f for t in tokens(vendor_brand(vendor)) for f in _forms(t)}
            core = [w for w in core if not (_forms(w) & brand)]
            same = [r for r in cand if r[2] == vendor and _gen_ver(tokens(r[1]), ver) == ver]
            def extra(r) -> int:  # title words besides brand, product words, version and edition words
                return sum(1 for t in tokens(r[1]) if t not in core and not (_forms(t) & brand) and t != ver
                           and not _GEN_EDITION.fullmatch(t) and t not in STOP_TITLE)
            same.sort(key=lambda r: (extra(r), len(tokens(r[1])), -r[6]))
            line = self._line_hit(same[0]) if same else None
        if not core:
            return None
        return {"vendor": vendor, "core": core, "version": ver, "anchor": line.line_id if line else None}

    def _gen_lines(self, words: list[str], cols: str) -> list:
        con = self._con()
        out: dict[str, tuple] = {}
        for w in words:
            if len(w) < 2:
                continue
            for r in con.execute(f"SELECT {cols} FROM lines l WHERE lower(l.title) LIKE ? LIMIT 400", (f"%{w}%",)):
                out[r[0]] = r
        return list(out.values())

    def newer_priced(self, line_or_text: str, limit: int = 3) -> list[LineHit]:
        """Lines of the SAME product and edition in the same or a newer version that a new buyer can buy at a price
        (n_priced_new > 0), nearest version first; why = «новая версия того же продукта». Same vendor, every product
        word of the request in the title, no other edition word added when the request names one. Empty when nothing
        is priced (the agent says so; no unrelated product)."""
        g = self.generation(line_or_text)
        if not g:
            return []
        cols = ", ".join("l." + c.strip() for c in _LINE_COLS.split(","))
        rows = self._con().execute(f"SELECT {cols} FROM lines l WHERE l.vendor=? AND l.n_priced>0", (g["vendor"],)).fetchall()
        named_ed = [w for w in g["core"] if _GEN_EDITION.fullmatch(w)]
        req = float(g["version"])
        found = []
        for r in rows:
            if r[0] == g["anchor"]:
                continue
            tt = tokens(r[1])
            if not all(w in tt for w in g["core"]):
                continue
            v = _gen_ver(tt, g["version"])
            if v is None or float(v) < req:
                continue
            extra_ed = [t for t in tt if _GEN_EDITION.fullmatch(t) and t not in g["core"]]
            if named_ed and extra_ed:
                continue  # «Windows 10 Pro» is not «Windows 11 Pro for Workstations»
            h = self._line_hit(r)
            if h.n_priced_new == 0:
                continue
            home = bool(re.search(r"для дома|home|домашн", r[1], re.I)) and not re.search(r"бизнес|business", r[1], re.I)
            found.append(((float(v) - req, home, len(tt), h.price_min or 0), h))
        found.sort(key=lambda x: x[0])
        out = []
        for _, h in found[:limit]:
            h.why = "новая версия того же продукта"
            out.append(h)
        return out

    def _similar_anchor(self, text: str) -> tuple[LineHit | None, list[str]]:
        """The line that a free-text product name points at, and the request words. Words that no line title,
        vendor or alias holds («fortress», «2030») are dropped first: they name what does not exist."""
        toks = [t for t in query_tokens(text) if t not in LICENCE_WORDS]
        if not toks:
            return None, []
        voc = self._speller_get().vocab
        known = [t for t in toks if (len(t) < 4 and not _VERSION.fullmatch(t)) or t in voc
                 or (_VERSION.fullmatch(t) is None and any(f in voc for f in _forms(t)))]
        known = [t for t in known if not _VERSION.fullmatch(t)] or known
        for q in (known, toks):
            if not q:
                continue
            hits = self.search_lines(" ".join(q), limit=8)
            if hits:
                best = max(hits[:8], key=lambda h: (_cover(q, tokens(h.title) + tokens(h.vendor)), h.n_priced > 0, h.score))
                return best, toks
        return None, toks

    def _similar_rank(self, h: LineHit, qt: list[str]) -> float:
        sc = 2.0 * _cover(qt, tokens(h.title)) if qt else 0.0
        if self._con().execute(
                "SELECT 1 FROM offers WHERE line_id=? AND price IS NOT NULL AND license_kind IN ('new','subscription') "
                "AND (term_months IN (0, 12) OR term_months IS NULL) LIMIT 1", (h.line_id,)).fetchone():
            sc += 1.0  # the default purchase (new licence, 1 year or perpetual) is in this line
        return sc

    def _class_group(self, anchor: LineHit) -> list:
        """Lines of the same class as anchor: the same level-3 product name (aliases) first, then the lines of the
        same level-2 category that share a title word (not the brand) with the anchor."""
        con = self._con()
        cols = ", ".join("l." + c.strip() for c in _LINE_COLS.split(","))
        al = (con.execute("SELECT aliases FROM lines WHERE line_id=?", (anchor.line_id,)).fetchone() or [""])[0] or ""
        from .names import vendor_brand

        brand = {f for t in tokens(vendor_brand(anchor.vendor)) for f in _forms(t)}
        words = [t for t in tokens(anchor.title) if t not in STOP_TITLE and t not in GENERIC and not (_forms(t) & brand)
                 and not _VERSION.fullmatch(t) and len(t) >= 3]
        out = []
        if words:  # the vendor's lines that share a product word («Photoshop Elements» -> «Photoshop», «Photoshop CC»)
            rows = con.execute(f"SELECT {cols} FROM lines l WHERE l.vendor=? LIMIT 3000", (anchor.vendor,)).fetchall()
            out += [r for r in rows if any(_tok_match(w, t) for w in words[:1] for t in tokens(r[1]))]
        for name in [a.strip() for a in al.split(";") if a.strip()][:4]:
            out += con.execute(f"SELECT {cols} FROM lines l WHERE l.aliases LIKE ? LIMIT 60", (f"%{name}%",)).fetchall()
        l2 = self._level2(anchor.category_id)
        if l2 is not None:
            cats = [r[0] for r in con.execute("SELECT id FROM categories WHERE id=? OR parent_id=? OR parent_id IN "
                                              "(SELECT id FROM categories WHERE parent_id=?)", (l2, l2, l2))]
            if cats and words:
                rows = con.execute(f"SELECT DISTINCT {cols} FROM lines l JOIN line_categories lc ON lc.line_id=l.line_id "
                                   f"WHERE lc.category_id IN ({','.join('?' * len(cats))}) LIMIT 3000", cats).fetchall()
                out += [r for r in rows if any(_tok_match(w, t) for w in words for t in tokens(r[1]))]
        return out

    def _level2(self, category_id: int) -> int | None:
        con = self._con()
        cur, seen = category_id, set()
        while cur is not None and cur not in seen:
            seen.add(cur)
            r = con.execute("SELECT parent_id, level FROM categories WHERE id=?", (cur,)).fetchone()
            if not r:
                return None
            if r[1] == 2:
                return cur
            if r[1] < 2:
                return None
            cur = r[0]
        return None

    def vendor_known(self, text: str) -> VendorHit | None:
        """Does the text name a vendor of the feed (vendor name, its brand words, its URL slug, Russian or Latin form,
        brand aliases: «касперский» = kaspersky, «др веб» = drweb)? Return the vendor with its number of offers,
        priced offers and lines, else None. Lets the agent tell «вендор есть в каталоге, такого продукта нет»
        («Kaspersky NeuroShield») from «такого вендора и продукта в каталоге нет» («Zorblax Antivirus»)."""
        from .names import vendor_brand
        from .search import variants as _variants

        toks = tokens(fix_lookalikes(text or ""))
        if not toks:
            return None
        forms: dict[str, str] = {}
        for t in toks:
            for v in _variants(t):
                for f in (v, cyr2lat(v), lat2cyr(v)):
                    forms.setdefault(f, t)
        for a, b in zip(toks, toks[1:]):  # «др веб» -> drweb, «мой офис» -> мойофис
            for v in [a + b, *_variants(a + b)]:
                for f in (v, cyr2lat(v), cyr2lat(v).replace("v", "w")):
                    forms.setdefault(f, a + " " + b)
        con = self._con()
        best = None
        for vendor, slug, n_lines in con.execute("SELECT vendor, vendor_slug, count(*) FROM lines GROUP BY vendor, vendor_slug"):
            brand = [t for t in tokens(vendor_brand(vendor)) if t not in _VENDOR_GENERIC]
            hit = None
            if slug and len(slug) >= 3 and slug.replace("-", "") in forms:
                hit = forms[slug.replace("-", "")]
            # a brand word of 3+ letters, or a short brand with a digit («Р7» = R7)
            elif brand and all((len(t) >= 3 or (len(t) == 2 and re.search(r"\d", t) and re.search(r"\D", t)))
                               and (t in forms or cyr2lat(t) in forms) for t in brand):
                hit = " ".join(forms.get(t) or forms.get(cyr2lat(t)) for t in brand)
            if hit and (best is None or n_lines > best[2]):
                best = (vendor, hit, n_lines)
        if best is None:
            return None
        n, npr = con.execute("SELECT count(*), sum(price IS NOT NULL) FROM offers WHERE vendor=?", (best[0],)).fetchone()
        return VendorHit(vendor=best[0], matched=best[1], n_offers=n, n_priced=npr or 0, n_lines=best[2])

    def outside_class(self, text: str, limit: int = 5, quantity: int | None = None) -> OutsideHit | None:
        """A product the client names that the catalog does NOT sell (outside.yaml: Tableau, Power BI, Zoom, Veeam,
        Jira, ... about 100 names) -> its software class and the catalog's priced lines of that class (class_lines).
        Each line has why = «не аналог, а продукты того же класса: <class>». None when the text names no such product,
        or when the catalog holds it (its vendor, or a line whose title holds the product name). A class marked
        «none» in outside.yaml returns no lines and note = its none_note («в каталоге нет продуктов этого класса»)."""
        from .outside import NOTE, find_product, load_outside

        hit = find_product(text)
        if hit is None:
            return None
        prod, form = hit
        if self.vendor_known(form) is not None:
            return None
        ftoks = tokens(form)
        for h in self.search_lines(form, limit=5):
            tt = tokens(h.title)
            if ftoks and all(t in tt for t in ftoks):
                return None
        cls = load_outside()["classes"][prod["class"]]
        from .units import unit_from_text

        out = self.class_lines(prod["class"], quantity=quantity, limit=limit, client_unit=unit_from_text(text))
        for h in out:
            h.why = f"{NOTE}: {cls['title']}"
        note = str(cls.get("none_note") or "в каталоге нет продуктов этого класса") if cls.get("none") else NOTE
        return OutsideHit(product=prod["name"], vendor=prod.get("vendor"), matched=form, class_id=prod["class"],
                          class_title=cls["title"], note=note, lines=out)

    def class_lines(self, class_id: str, quantity: int | None = None, limit: int = 5,
                    client_unit: str | None = None) -> list[LineHit]:
        """The catalog's priced software lines of one outside class (outside.yaml), wave 11 rules:
        - title_rx on the line title, cat_rx (optional) on its category path, exclude_rx (optional) on the title;
        - software only (no hardware line), no add-on line;
        - unit: a server, core or site licence is never a class-mate for a count of people or PCs (quantity > 1),
          and its total is not computed; the client's own unit word (client_unit) must fit the line's unit when known;
        - price band: a line whose lowest new price is above 20 × the median of the other candidates is dropped, and
          a line whose total for the quantity is above 10 × the lowest total of the candidates is dropped;
        - order: Russian vendors first, lines a new buyer can buy, known suites, more priced offers; 2 per vendor."""
        from statistics import median

        from .needs import load_needs
        from .outside import cat_rx, class_rx, exclude_rx, load_outside
        from .units import SERVER_SIDE_UNITS, same_unit

        cls = load_outside()["classes"][class_id]
        if cls.get("none"):
            return []
        rx, crx, xrx = class_rx(class_id), cat_rx(class_id), exclude_rx(class_id)
        need = next((n for n in load_needs() if n["id"] == cls.get("need")), None)
        need_cats = set(need["category_ids"]) if need else set()
        con = self._con()
        rows = self.__dict__.get("_priced_lines")
        if rows is None:
            rows = con.execute(f"SELECT {_LINE_COLS} FROM lines WHERE n_priced>0").fetchall()
            self._priced_lines = rows
        hw = self.__dict__.get("_hw_lines")
        if hw is None:
            hw = {r[0] for r in con.execute("SELECT line_id FROM lines WHERE product_type='hardware'")}
            self._hw_lines = hw
        cand = [r for r in rows if r[0] not in hw and rx.search(r[1]) and (crx is None or crx.search(r[4] or ""))
                and not (xrx is not None and xrx.search(r[1]))]
        if need_cats and not crx:
            in_need = [r for r in cand if con.execute(
                f"SELECT 1 FROM line_categories WHERE line_id=? AND category_id IN ({','.join('?' * len(need_cats))}) LIMIT 1",
                (r[0], *need_cats)).fetchone()]
            cand = in_need if len(in_need) >= min(limit, 2) else cand
        hits = [self._line_hit(r) for r in cand]
        hits = [h for h in hits if not h.is_addon]
        multi = bool(quantity) and int(quantity) > 1
        if multi:
            hits = [h for h in hits if h.unit_kind not in SERVER_SIDE_UNITS]
        if client_unit:
            hits = [h for h in hits if h.unit_kind in ("", "unknown") or same_unit(client_unit, h.unit_kind)
                    or {client_unit, h.unit_kind} <= {"user", "workstation", "device", "node", "mailbox"}]
        self._price_new(hits, None, None)
        prices = [h.price_min for h in hits if h.price_min]
        if len(prices) >= 3:
            med = Decimal(str(median(prices)))
            hits = [h for h in hits if h.price_min is None or h.price_min <= med * 20]
        hits.sort(key=lambda h: (not h.is_russian, h.n_priced_new == 0, -_known_bonus(h.title, h.vendor), -h.n_priced))
        out, per_vendor = [], {}
        for h in hits:
            if per_vendor.get(h.vendor, 0) >= 2:
                continue
            per_vendor[h.vendor] = per_vendor.get(h.vendor, 0) + 1
            out.append(h)
            if len(out) >= limit + 3:
                break
        out = out[:limit]
        shown = [h.price_min for h in out if h.price_min]
        if len(shown) >= 3:  # the same band on the lines that are shown (one line never 20 × the others)
            med = Decimal(str(median(shown)))
            out = [h for h in out if h.price_min is None or h.price_min <= med * 20]
        if quantity:
            self._price_new(out, quantity, None)
            tots = [h.price_for_quantity for h in out if h.price_for_quantity]
            if tots:
                low = min(tots)
                out = [h for h in out if h.price_for_quantity is None or h.price_for_quantity <= low * 10]
        return out[:limit]

    def need_categories(self, text: str) -> list[NeedHit]:
        from .needs import match_needs

        return match_needs(text, self)


# ---------- helpers ----------
def _ue(s):
    """HTML entities of an old catalog file decoded on read (wave 11; the ingest decodes them since wave 11)."""
    if not s or "&" not in s:
        return s
    import html  # noqa: PLC0415

    for _ in range(3):
        u = html.unescape(s)
        if u == s:
            break
        s = u
    return s


_RANGE = re.compile(r"(\d{1,5})\s*(?:-|–|—|до)\s*(\d{1,5})\s*(?:шт|мест|рабоч|компьютер|пк|пользовател|сотрудник|устройств|узл|ящик|человек|лиценз)", re.I)
_CONSOLE = re.compile(r"центр\w* управлени|консол\w* управлени|security center", re.I)
_EDU = re.compile(r"школ|гимнази|лице[йя]|колледж|техникум|вуз|университет|институт|академи|образоват|учебн|детск\w* сад", re.I)


def _mismatch(res: PickResult, want_kind: str, want_term, edu: bool, org: str | None, quantity, client_type) -> list[str]:
    """What of the client's request the offer does not fit (empty = it fits)."""
    from .variants import NEW_KINDS, value_text

    o = res.offer
    out = []
    if want_kind == "new":
        if o.license_kind not in NEW_KINDS:
            out.append(f"тип лицензии: {value_text('license_kind', o.license_kind)}, а нужна новая")
    elif o.license_kind != want_kind:
        out.append(f"тип лицензии: {value_text('license_kind', o.license_kind)}, а нужно: {value_text('license_kind', want_kind)}")
    if want_term is not None and o.term_months is not None and o.term_months != want_term:
        out.append(f"срок {value_text('term_months', o.term_months)}, а нужен {value_text('term_months', want_term)}")
    elif want_term is None and o.term_months not in (None, 0, 12) and o.license_kind in ("new", "subscription"):
        out.append(f"срок {value_text('term_months', o.term_months)}, а по умолчанию нужен 1 год")
    if not edu and o.org_type == "academic":
        out.append("лицензия для образования, а клиент не образовательная организация")
    if not edu and org not in ("government",) and o.org_type == "government":
        out.append("лицензия для госорганизаций")
    if org not in ("nonprofit",) and o.org_type == "nonprofit":
        out.append("лицензия для НКО")
    if quantity and res.covers is not None and res.covers < int(quantity):
        out.append(f"покрывает {res.covers}, а нужно {quantity}")
    if client_type and o.client_types and client_type not in o.client_types:
        out.append(f"только для: {', '.join(o.client_types)}")
    return out


def _bundle(part: list[PickResult], full: list[PickResult]) -> PickResult | None:
    """Two partial variants of different lines that together cover every need: one bundle variant."""
    for i, a in enumerate(part):
        for b in part[i + 1:]:
            if a.line_id == b.line_id or a.total is None or b.total is None:
                continue
            if any(x in a.missing_needs and x in b.missing_needs for x in a.missing_needs):
                continue
            if full and a.offer.id == full[0].offer.id:
                continue
            cov = list(dict.fromkeys(a.covers_needs + b.covers_needs))
            return PickResult(status="exact", offer=a.offer, line_id=a.line_id, quantity=a.quantity, covers=a.covers,
                              total=a.total + b.total, price_unit=a.price_unit, bundle=[a, b], covers_needs=cov,
                              missing_needs=[],
                              explain=(f"Комплект из 2 позиций покрывает все задачи: «{a.offer.display_name}» "
                                       f"({', '.join(a.covers_needs)}) + «{b.offer.display_name}» "
                                       f"({', '.join(b.covers_needs)}). Итого {a.total + b.total} руб."))
    return None

def _norm_url(u: str) -> str:
    """A shop URL for comparison: no scheme, no «www.», no query, no trailing slash, lower case."""
    u = re.sub(r"[?#].*$", "", (u or "").strip().lower())
    u = re.sub(r"^https?://(?:www\.)?", "", u)
    return u.rstrip("/")


def _strict_cov(t: str, title_toks: list[str]) -> bool:
    """One client word names a title word: equal in any script form, or a long shared start (3/4 of the word, 4+
    letters; a word of 4 letters or less only when equal). Stricter than _cover: «альт» never covers «Altendorf»,
    «workmail» never covers «Workstation». A short name with a phrase alias («kes» = kaspersky endpoint security)
    covers only a title that holds every word of the phrase."""
    from .search import BRAND_ALIASES, has_cyr, has_lat

    tt = list(title_toks) + [a + b for a, b in zip(title_toks, title_toks[1:])]  # «RedCheck» = red + check
    forms = set(tt) | {cyr2lat(x) for x in tt} | {lat2cyr(x) for x in tt}

    def one(w: str) -> bool:
        cand = {w, cyr2lat(w) if has_cyr(w) and not has_lat(w) else w, lat2cyr(w) if has_lat(w) and not has_cyr(w) else w}
        for v in cand:
            if v in forms:
                return True
            if len(v) <= 4:
                continue
            k = max(4, -(-3 * len(v) // 4))
            if any(len(f) >= k and f[:k] == v[:k] for f in forms):
                return True
        return False
    if one(t):
        return True
    from .search import alias_of

    return any(all(one(w) for w in phrase.split() if not w.isdigit()) for phrase in alias_of(t))


def _cover(toks: list[str], title_toks: list[str]) -> float:
    """Share of query words that start a title word (any script form, 4-letter prefix)."""
    from .search import variants as _variants

    forms = set(title_toks) | {cyr2lat(t) for t in title_toks} | {lat2cyr(t) for t in title_toks}
    hit = 0
    for t in toks:
        vs = [v[:4] for v in _variants(t)]
        if any(f.startswith(v) for v in vs for f in forms):
            hit += 1
    return hit / max(1, len(toks))


_VERSION = re.compile(r"v?\d+(?:\.\d+)*")
_SLUG_STOP = {"dlya", "для", "i", "и", "na", "на", "s", "с", "v", "в", "po", "по", "ot", "the", "for", "and", "of", "x",
              "tip", "litsenzii", "litsenziya", "license", "licence"}
STOP_TITLE = {"для", "и", "на", "с", "в", "по", "for", "and", "the", "of", "программный", "комплекс", "программное",
              "обеспечение", "программа", "программы"}

# Words of vendor names that do not name a vendor on their own.
_VENDOR_GENERIC = {"программы", "и", "лицензии", "лаборатория", "software", "systems", "technologies", "technology", "group",
                   "inc", "ltd", "llc", "corporation", "corp", "company", "solutions", "компания", "группа", "ооо", "ао", "the",
                   "soft", "софт", "pro", "security", "antivirus", "антивирус", "office", "cloud", "data", "digital", "it",
                   "labs", "lab", "international", "development", "de", "computer", "computers", "networks", "media"}
# A product generation in a request: a year, a small version number or x.y («Windows 10», «Office 2019», «1.8»).
_GEN_VERSION = re.compile(r"(?:19|20)\d\d|[1-9]\d?|\d+\.\d+")
_GEN_STOP = {"сколько", "стоит", "стоимость", "цена", "цену", "купить", "нужен", "нужна", "нужно", "есть", "ли", "хочу",
             "почем", "лицензия", "лицензии", "лицензию", "ключ", "версия", "версии", "а", "у", "вас", "какая", "какой"}
_GEN_EDITION = re.compile(r"pro|professional|home|enterprise|education|standard|datacenter|essentials|ultimate|"
                          r"стандартн\w*|профессиональн\w*|корпоративн\w*|server|сервер\w*|workstations?", re.I)
# Client words that ask for a non-default licence kind: then legalization, upgrade, renewal, support or academic may lead.
ASK_SPECIAL = re.compile(r"легализ|\bggk\b|get genuine|обновлени|апгрейд|upgrade|продлени|продлить|renewal|техподдерж|"
                         r"поддержк|учебн|академ|образоват|вуз|школ", re.I)

_ASK_KIND = [(re.compile(r"легализ|\bggk\b|get genuine", re.I), "legalization"),
             (re.compile(r"продлени|продлить|renewal", re.I), "renewal"),
             (re.compile(r"обновлени|апгрейд|upgrade", re.I), "upgrade"),
             (re.compile(r"техподдерж|поддержк", re.I), "support")]


def _gen_ver(title_toks: list[str], like: str) -> str | None:
    """The first version token of a title with the same shape as like (a year for a year, a number for a number)."""
    year = len(like) == 4
    for t in title_toks:
        if not _GEN_VERSION.fullmatch(t):
            continue
        if (len(t) == 4) == year and ("." in t) == ("." in like):
            return t
    return None


def _forms(t: str) -> set[str]:
    from .search import variants as _variants

    out = set()
    for v in _variants(t):
        out |= {v, cyr2lat(v), lat2cyr(v)}
    return out


def _ver_eq(a: str, b: str) -> bool:
    """Versions are equal across the shop's slug spelling: «11» = «11.0» = «110» (slug of «11.0»), «5.0» = «50»."""
    a, b = a.lstrip("v"), b.lstrip("v")
    if a == b:
        return True
    ja, jb = a.replace(".", ""), b.replace(".", "")
    return ja == jb or ja == jb + "0" or jb == ja + "0"


def _tok_match(a: str, b: str) -> bool:
    """Two words name the same thing: equal numbers, or a shared 4-letter start in any script form
    («standartnyiy» ~ «стандартный», «cryptopro» ~ «криптопро»)."""
    if _VERSION.fullmatch(a) or _VERSION.fullmatch(b):
        return _ver_eq(a, b)
    fa, fb = _forms(a), _forms(b)
    if fa & fb:
        return True
    for x in fa:
        for y in fb:
            n = min(len(x), len(y))
            if n < 3:
                continue
            k = 0
            while k < n and x[k] == y[k]:
                k += 1
            # a long shared start: «standartnyiy» ~ «стандартный», «pro» ~ «professional»; not «kriptoarm» ~ «криптоключ»
            if k >= 3 and k >= 0.75 * n:
                return True
    return False


def _squash(code: str) -> str:
    """Article key: lowercase, every Cyrillic look-alike letter as Latin (articles are codes:
    «ASCON_ОО-0072240» holds Cyrillic О), no spaces, dashes, dots or underscores."""
    from .search import _TO_LAT

    return re.sub(r"[\s\-_.]", "", code.lower().replace("ё", "е").translate(_TO_LAT))


# An article-like code with no digit: Latin parts joined by dashes, dots or underscores («int-rst-pl»), or 3+ short
# Latin parts with spaces («INT RST PL»).
_CODE_LIKE = re.compile(r"[a-z0-9]+(?:[-_.][a-z0-9]+){2,}|[a-z0-9]{1,4}(?: [a-z0-9]{1,4}){2,}")


_LOOKALIKE_DIGITS = [{"5", "s"}, {"0", "o"}, {"1", "l"}, {"1", "i"}, {"8", "b"}, {"2", "z"}, {"6", "g"}]


def _same_shape(a: str, b: str) -> bool:
    """A one-character substitution keeps the character class (digit for digit, letter for letter): «KL4863RANFV»
    is a typo of «KL4863RANFW», «int-rst-pl» is not a typo of a model code."""
    if len(a) != len(b):
        return True
    diff = [i for i in range(len(a)) if a[i] != b[i]]
    if len(diff) != 1:
        return True
    x, y = a[diff[0]], b[diff[0]]
    return x.isdigit() == y.isdigit() or {x, y} in _LOOKALIKE_DIGITS


def _edit1(a: str, b: str) -> bool:
    """True when a and b differ by at most one substitution, insertion or deletion (or one swap)."""
    if a == b:
        return True
    la, lb = len(a), len(b)
    if abs(la - lb) > 1:
        return False
    if la == lb:
        diff = [i for i in range(la) if a[i] != b[i]]
        return len(diff) == 1 or (len(diff) == 2 and diff[1] == diff[0] + 1 and a[diff[0]] == b[diff[1]] and a[diff[1]] == b[diff[0]])
    if la > lb:
        a, b = b, a
    i = 0
    while i < len(a) and a[i] == b[i]:
        i += 1
    return a[i:] == b[i + 1:]


# Add-on lines by title: add-ons, plug-ins, connectors, modules, extensions, support and maintenance, migration
# (checked on the line titles of the 30 biggest software vendors of the feed, 2026-11-26: Zoho «… Addons», VMware
# «… Add-On», «Basic Support/Subscription …», IMSI «… Plug-in», Ipswitch «… Module», SOLIDWORKS «… Module», RSA
# «SecurCare Extended Maintenance …», Rockwell «… Migration», MDaemon «ActiveSync», «Connector for Outlook»).
ADDON_TITLE = re.compile(r"\badd-?ons?\b|\bplug-?ins?\b|плагин|дополнени|\bmodules?\b|модул[ьяиейю]\b|\bconnector\b|"
                         r"коннектор|\bactivesync\b|\bextensions?\b|расширенн\w* поддержк|\bsupport\b|техподдерж|"
                         r"maintenance|securcare|сертификат\w* (?:на )?(?:тех\w* )?поддержк|продлени|миграц|\bmigration\b|"
                         r"\bcal\b|клиентск\w* лицензи", re.I)
# Words that make an add-on when they follow a base title of the same vendor («MDaemon AntiVirus» = anti-virus of the
# MDaemon mail server; «Kaspersky Anti-Virus» has no base line «Kaspersky» and stays a product).
ADDON_AFTER_BASE = re.compile(r"(?:anti-?virus|antivirus|anti-?spam|antispam|webmail|outlook|for outlook)\b", re.I)
DRWEB_FAMILY = {"LBW": "workstation", "LBS": "server", "LBG": "gateway", "LBM": "mail", "LBP": "mobile"}
DRWEB_WANT: list[tuple[re.Pattern, str]] = [
    (re.compile(r"gateway|шлюз|интернет[- ]шлюз", re.I), "gateway"),
    (re.compile(r"mail security|почтов|mail server", re.I), "mail"),
    (re.compile(r"server security|файлов\w* сервер|серверн|\bсервер(?:а|ов)?\b", re.I), "server"),
    (re.compile(r"mobile|мобильн|android|андроид", re.I), "mobile"),
    (re.compile(r"desktop|рабоч\w* станц|рабоч\w* мест|\bпк\b|компьютер|десктоп", re.I), "workstation"),
]
_EDITION_WORD = re.compile(r"se|standard|standart|стандарт\w*|pro|professional|профессиональн\w*|enterprise|premium|"
                           r"basic|базов\w*|ultimate|plus|плюс|advanced|расширенн\w*|select|essentials|business|бизнес",
                           re.I)

# Functional classes of products: an analog must share one with the line.
_CLASS_RX = {
    "office": re.compile(r"офис|office|р7|текстов\w* редактор|табличн", re.I),
    "mail": re.compile(r"почт|mail|exchange|communigate|mdaemon|groupware", re.I),
    "antivirus": re.compile(r"антивирус|endpoint|комплексная защита|security space|internet security|защита рабоч", re.I),
    "os": re.compile(r"linux|линукс|windows(?! server cal)|операционн|\bос\b|альт рабоч|альт сервер|astra|ред ос", re.I),
    "cad": re.compile(r"\bcad\b|autocad|nanocad|нанокад|компас|сапр|revit|solidworks", re.I),
    "backup": re.compile(r"backup|бэкап|резервн|acronis|veeam", re.I),
    "vks": re.compile(r"видеоконф|вкс|zoom|trueconf|webinar|вебинар|videoconf", re.I),
    "virt": re.compile(r"виртуализ|vmware|vsphere|hyper-v|zvirt|брест|virtualiz", re.I),
    "dbms": re.compile(r"субд|\bsql\b|postgres|database|oracle|tantor|jatoba", re.I),
    "vpn": re.compile(r"\bvpn\b|континент|vipnet|криптошлюз|ngfw|межсетев", re.I),
    "edms": re.compile(r"\bсэд\b|документооборот|directum|docsvision|тезис|ecm", re.I),
    "crypto": re.compile(r"криптопро|csp\b|электронн\w* подпис|\bэцп\b|рутокен|jacarta|etoken", re.I),
}
_KNOWN = re.compile(r"мойофис|р7|kaspersky|касперск|dr\.?web|доктор веб|astra linux|ред ос|альт |communigate|mdaemon|"
                    r"microsoft office|windows|компас|nanocad|кибер бэкап|postgres|криптопро|рутокен|битрикс|autocad|acronis", re.I)


_NICHE_ENV = re.compile(r"виртуальн\w* и облачн|систем\w* хранени|для серверов|шлюз|gateway|sharepoint|банкомат|"
                        r"embedded|встраиваем|for desktops|для mac|scada|industrial", re.I)
_NICHE = re.compile(r"виртуальн|облачн|cloud|систем\w* хранени|для серверов|файловых серверов|mobile|мобильн|шлюз|gateway|"
                    r"sharepoint|банкомат|atm|embedded|встраиваем|for desktops|для mac|linux|scada|ics|industrial|"
                    r"targeted|sandbox|anti targeted|edr|xdr|mdr|threat|private security network", re.I)


# Seat basis: people, workplaces, nodes, devices, mailboxes.
_SEAT_BASIS = re.compile(r"\bпк\b|пользовател|\bузл|\bузел|рабоч\w* (?:мест|станц)|устройств|почтов\w* (?:адрес|ящик)|"
                         r"ящик|сотрудник|компьютер|\busers?\b|\bnodes?\b|devices?|seats?|mailbox|защищаем\w* объект|"
                         r"учетн\w* запис|desktop|workstation", re.I)
_GATEWAY = re.compile(r"gateway|шлюз|почтов|mail|exchange|spam", re.I)
_PC = re.compile(r"\bпк\b|компьютер|ноутбук|рабоч\w* мест", re.I)
# The client counts people or workplaces.
_PEOPLE = re.compile(r"сотрудник|пользовател|\bпк\b|компьютер|рабоч\w* мест|человек|ящик|устройств|ноутбук|users?\b|seats?",
                     re.I)


def _classes(text: str) -> set[str]:
    return {k for k, rx in _CLASS_RX.items() if rx.search(text or "")}


def _known_bonus(title: str, vendor: str) -> float:
    return 3.0 if _KNOWN.search(f"{title} {vendor}") else 0.0
