"""Read API of the catalog (module A). Pure Python + SQLite, no model."""
from __future__ import annotations

import json
import re
import sqlite3
import threading
from collections import Counter
from decimal import Decimal

from .models import Category, LineHit, LookupHit, NeedHit, Offer, PickResult, VariantMatrix
from .names import BUYER_NOTES
from .search import GENERIC, LICENCE_WORDS, SOFT, Speller, build_match, cyr2lat, fix_lookalikes, lat2cyr, query_tokens, tokens
from .variants import line_variants as _line_variants
from .variants import DEFAULTS, _apply_slots, _distinct, _match, _norm_slot, soft_defaults
from .variants import pick_offer as _pick_offer
from .variants import price_offer as _price_offer

_LINE_COLS = ("line_id, title, vendor, category_id, category_path, n_offers, n_priced, n_available, "
              "price_min, is_russian, russian_source, russian_url, family_id")
_NL = 13  # number of line columns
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
        return LineHit(line_id=r[0], title=r[1], vendor=r[2], category_id=r[3], category_path=r[4] or "",
                       n_offers=r[5], n_priced=r[6], n_available=r[7],
                       price_min=Decimal(r[8]) if r[8] else None, is_russian=bool(r[9]),
                       russian_source=r[10], russian_url=r[11], family_id=r[12], score=round(score, 3))

    def _offer(self, r) -> Offer:
        return Offer(
            id=r[0], line_id=r[1], name=r[2], display_name=r[3], article=r[4], vendor_code=r[5], vendor=r[6],
            category_id=r[7], category_path=self._cat_path.get(r[7], ""), url=r[8],
            price=Decimal(r[9]) if r[9] else None, available=bool(r[10]), band_from=r[11], band_to=r[12],
            band_unit=r[13], qty_min=r[14], qty_max=r[15], price_unit=r[16], pack_size=r[17], edition=r[18],
            license_kind=r[19], term_months=r[20], org_type=r[21], delivery=r[22], product_type=r[23],
            sales_notes=r[24], description=r[25], params=json.loads(r[26] or "{}"), is_russian=bool(r[27]),
            russian_source=r[28], russian_url=r[29], buyer=r[30], buyer_note=BUYER_NOTES.get(r[30]),
            support_level=r[31], support_months=r[32], purpose=r[33], arch=r[34], family_id=r[35],
        )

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
                     limit: int = 8, quantity: int | None = None) -> list[LineHit]:
        """Find product lines. Ranking = text match (bm25) + boost for priced and available offers.
        A line whose title STARTS with the named product, of the vendor that owns that name, outranks a line that
        names it only as a target («Kaspersky Security для Microsoft Office 365» for «майкрософт офис»).
        Words found only in offer names («компас-строитель v23») bring the lines of those offers, with the offer
        ids and licence kinds. quantity: each hit says fits_quantity (a priced offer buys that many seats with no
        minimum raise) and price_for_quantity when one exact default pick exists; lines that do not fit rank lower."""
        hits = self._search(query, category_ids=category_ids, vendor=vendor, russian_only=russian_only,
                            product_type=product_type, priced_only=priced_only,
                            limit=max(limit, 30) if quantity else limit)
        if not quantity:
            return hits[:limit]
        from .variants import quantity_fit

        seat: dict[str, bool] = {}
        for h in hits:
            ok, pick, seat[h.line_id] = quantity_fit(self, h.line_id, int(quantity))
            h.fits_quantity = ok
            if pick is not None:
                h.price_for_quantity, h.offer_for_quantity = pick.total, pick.offer.id
        # stable: text rank inside each group; seat licences before per-server, storage and media-kit lines; a line with
        # a priced pick before one without; niche environments (virtual and cloud desktops, storage, gateways) last
        hits.sort(key=lambda h: (not h.fits_quantity, not seat[h.line_id], h.offer_for_quantity is None,
                                 bool(_NICHE_ENV.search(h.title))))
        return hits[:limit]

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

    def lookup(self, codes: list[str]) -> list[LookupHit]:
        """Resolve each code: article (exact, prefix, * wildcard, one-typo fuzzy), offer id, shop URL,
        URL slug or a name. Each hit carries the line of its first offer and the price status."""
        return [self._with_line(self._lookup_one(c)) for c in codes]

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
        hits = sorted(k for k in codes if abs(len(k) - len(q)) <= 1 and _edit1(q, k))
        if not hits:
            return None
        # Several articles one edit away: return them all, the agent asks which one.
        return hits[0], [i for k in hits for i in codes[k]], True

    def _lookup_one(self, code: str) -> LookupHit:
        raw = fix_lookalikes((code or "").strip())
        c = raw.lower()
        if not c:
            return LookupHit(code=code, status="not_found")

        def found(kind, offers, n=None, lines=None, **kw):
            return LookupHit(code=code, status="found", kind=kind, offers=offers[:10],
                             n_matched=n if n is not None else len(offers), lines=lines or [], **kw)

        m = re.fullmatch(r"(?:id\s*store\s*)?(\d+)", c)
        if m:
            o = self.get_offer(m.group(1))
            if o:
                return found("offer_id", [o])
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
        article_like = re.fullmatch(r"[0-9a-zа-я][0-9a-zа-я\-_./ ]{2,}", c) and re.search(r"\d", c) and len(c.split()) <= 2
        if article_like:
            offers = self._offers_where("vendor_code_lc=? OR url_code=?", (c, c))
            if offers:
                return found("article", offers)
            hi = c + "\uffff"
            offers = self._offers_where("(vendor_code_lc>=? AND vendor_code_lc<?) OR (url_code>=? AND url_code<?)",
                                        (c, hi, c, hi), limit=200)
            if offers:
                return found("prefix", offers)
            fz = self._fuzzy_article(c)
            if fz:
                offers = [o for o in (self.get_offer(i) for i in fz[1][:10]) if o]
                return found("article", offers, n=len(fz[1]), fuzzy=fz[2],
                             matched_code=offers[0].vendor_code if offers else fz[0])
        lines = self.search_lines(raw, limit=3)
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
            if o and (o.url.lower().find("/" + vslug + "/") >= 0):
                return "url", [o], [], "offer_id_in_url"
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
        hits = self.search_lines(" ".join(core), limit=8)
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

    def line_variants(self, line_id: str, family: bool = True, **slots) -> VariantMatrix:
        return _line_variants(self, line_id, family=family, **slots)

    def pick_offer(self, line_id: str, *, quantity: int | None = None, family: bool = True, **slots) -> PickResult:
        return _pick_offer(self, line_id, quantity=quantity, family=family, **slots)

    def price_offer(self, offer_id: str, quantity: int | None = None) -> PickResult:
        """Price ONE exact offer for a quantity (seats or pieces). Status exact | no_price | no_match |
        quantity_out_of_band (nearest = offers of the same line and slots whose band holds the quantity)."""
        return _price_offer(self, str(offer_id), quantity)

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

    def auto_pick(self, line_id: str, quantity: int | None, **slots) -> PickResult:
        """pick_offer with the standard defaults (new licence, 12 months, commercial), each one added only
        while offers still match. An ambiguous rest is closed by the default value of the split slot, else by
        the cheapest priced candidate; explain says which choice the catalog made."""
        rem = self._offers_of(line_id)
        s = dict(slots)
        rem, failed, _, _ = _apply_slots(rem, s)
        if failed:
            return self.pick_offer(line_id, quantity=quantity, family=False, **slots)
        rem, _ = soft_defaults(rem, s)  # defaults below must match a commercial, non-renewal offer
        for k, v in DEFAULTS.items():
            if s.get(k) is not None or k == "org_type":
                continue  # org_type: pick_offer drops academic, government, NGO and home offers, keeps unknown ones
            nxt = [o for o in rem if _match(o, k, _norm_slot(k, v))]
            if nxt:
                s[k], rem = v, nxt
        res = self.pick_offer(line_id, quantity=quantity, family=False, **s)
        for _ in range(4):
            if res.status != "ambiguous" or not res.candidates:
                break
            ok = [c for c in res.candidates if c.status == "exact"] or res.candidates
            best = min(ok, key=lambda c: (c.total is None, c.total or 0))
            dim = res.split_slot
            if dim and dim != "variant" and dim != "band":
                val = getattr(best.offer, dim, None)
                res2 = self.pick_offer(line_id, quantity=quantity, family=False, **{**s, dim: val})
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
        - nothing priced: no_price results of the best lines, so the agent says it and hands off."""
        from .needs import hint_stems, needs_for
        from .variants import NOT_DEFAULT_KINDS, SERVER_BASIS as _SERVER_BASIS, fit, seats_per_unit

        needs = needs_for(category_ids or [], text, need_id)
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
            return sc + r[_NL] + 0.5 * _known_bonus(r[1], r[2])

        def seat_ok(res: PickResult) -> bool:
            o = res.offer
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
            res = self.auto_pick(r[0], quantity, **slots)
            if res.status != "exact" or not seat_ok(res):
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
            if why:
                res.explain = (res.explain + " Почему: " + "; ".join(why) + ".").strip()
            good.append((res, r))
            if len({x[1][2] for x in good}) >= n and len(good) >= n + 2:
                break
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
            none.append(PickResult(status="no_price", offer=offs[0], line_id=r[0], quantity=quantity,
                                   price_unit=offs[0].price_unit,
                                   explain=(f"«{r[1]}»: в каталоге есть, но цены в фиде нет (цена по запросу у менеджера). "
                                            "Позиций с ценой под эту задачу в фиде нет.")))
            if len(none) >= n:
                break
        return none

    def analogs(self, line_id: str, *, russian_only: bool = False, limit: int = 5) -> list[LineHit]:
        """Lines of the same functional class (office suite for an office suite, mail server for a mail server),
        from the line's own categories and the categories of its needs. Known suites rank first. Lines with no
        price stay in the list (n_priced=0: «есть, цена по запросу»). At most 2 lines per vendor."""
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
            out.append(self._line_hit(r[:_NL], s))
            if len(out) >= limit:
                break
        return out

    def similar(self, line_or_text: str, limit: int = 5) -> list[LineHit]:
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
            anchor, qt = self._similar_anchor(line_or_text)
            if anchor is None:
                return []
        cols = ", ".join("l." + c.strip() for c in _LINE_COLS.split(","))
        seen = set(exclude)
        out: list[LineHit] = []

        def add(rows, why: str, cap: int):
            hits, ids = [], set()
            for r in rows:
                if r[0] in seen or r[0] in ids:
                    continue
                ids.add(r[0])
                h = self._line_hit(r[:_NL])
                h.score = round(self._similar_rank(h, qt), 3)
                h.why = why
                hits.append(h)
            hits.sort(key=lambda h: (h.n_priced == 0, -h.score, -h.n_priced))
            for h in hits[:cap]:
                seen.add(h.line_id)
                out.append(h)

        fam = [anchor.line_id, *product_siblings(self, anchor.line_id, {"edition": "*"}), *edition_lines(self, anchor)]
        fam += [r[0] for r in con.execute("SELECT line_id FROM lines WHERE family_id=?", (anchor.family_id,))]
        rows = [con.execute(f"SELECT {cols} FROM lines l WHERE l.line_id=?", (x,)).fetchone() for x in dict.fromkeys(fam)]
        add([r for r in rows if r], "та же линейка, другая редакция", limit)
        if len(out) < limit:
            group = self._class_group(anchor)
            same = [r for r in group if r[2] == anchor.vendor]
            add(same, "тот же вендор, тот же класс", limit - len(out))
        if len(out) < limit:
            other = [r for r in self._class_group(anchor) if r[2] != anchor.vendor]
            add(other, "другой вендор, тот же класс", limit - len(out))
        return out[:limit]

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

    def need_categories(self, text: str) -> list[NeedHit]:
        from .needs import match_needs

        return match_needs(text, self)


# ---------- helpers ----------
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
_PC = re.compile(r"\bпк\b|компьютер|ноутбук|рабоч\w* мест", re.I)
# The client counts people or workplaces.
_PEOPLE = re.compile(r"сотрудник|пользовател|\bпк\b|компьютер|рабоч\w* мест|человек|ящик|устройств|ноутбук|users?\b|seats?",
                     re.I)


def _classes(text: str) -> set[str]:
    return {k for k, rx in _CLASS_RX.items() if rx.search(text or "")}


def _known_bonus(title: str, vendor: str) -> float:
    return 3.0 if _KNOWN.search(f"{title} {vendor}") else 0.0
