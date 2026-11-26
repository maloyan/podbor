"""Read API of the catalog (module A). Pure Python + SQLite, no model."""
from __future__ import annotations

import json
import re
import sqlite3
import threading
from decimal import Decimal

from .models import Category, LineHit, LookupHit, NeedHit, Offer, PickResult, VariantMatrix
from .search import GENERIC, Speller, build_match, query_tokens, tokens
from .variants import line_variants as _line_variants
from .variants import pick_offer as _pick_offer

_LINE_COLS = ("line_id, title, vendor, category_id, category_path, n_offers, n_priced, n_available, "
              "price_min, is_russian, russian_source")
_OFFER_COLS = ("id, line_id, name, display_name, article, vendor_code, vendor, category_id, url, price, available, "
               "band_from, band_to, band_unit, qty_min, qty_max, price_unit, pack_size, edition, license_kind, "
               "term_months, org_type, delivery, product_type, sales_notes, description, params_json, is_russian, "
               "russian_source")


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
                       russian_source=r[10], score=round(score, 3))

    def _offer(self, r) -> Offer:
        return Offer(
            id=r[0], line_id=r[1], name=r[2], display_name=r[3], article=r[4], vendor_code=r[5], vendor=r[6],
            category_id=r[7], category_path=self._cat_path.get(r[7], ""), url=r[8],
            price=Decimal(r[9]) if r[9] else None, available=bool(r[10]), band_from=r[11], band_to=r[12],
            band_unit=r[13], qty_min=r[14], qty_max=r[15], price_unit=r[16], pack_size=r[17], edition=r[18],
            license_kind=r[19], term_months=r[20], org_type=r[21], delivery=r[22], product_type=r[23],
            sales_notes=r[24], description=r[25], params=json.loads(r[26] or "{}"), is_russian=bool(r[27]),
            russian_source=r[28],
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
                     limit: int = 8) -> list[LineHit]:
        """Find product lines. Ranking = text match (bm25) + boost for priced and available offers."""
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
        toks = query_tokens(query)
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
            rows = self._run_match(sql, build_match(toks, "or"), args)
        qn = " ".join(toks)
        scored = []
        top_bm = max((-r[-1] for r in rows), default=1.0) or 1.0
        for r in rows:
            boost, bm = r[-2], r[-1] / top_bm * 10.0
            title_toks = tokens(r[1])
            cover = sum(1 for t in toks if any(tt.startswith(t[:4]) for tt in title_toks)) / max(1, len(toks))
            extra = len([t for t in title_toks if t not in GENERIC]) - len(toks)
            s = -bm + boost + 4.0 * cover - 0.15 * max(0, extra)
            if " ".join(title_toks).startswith(qn):
                s += 2.0
            scored.append((s, r))
        scored.sort(key=lambda x: -x[0])
        return [self._line_hit(r[:-2], s) for s, r in scored[:limit]]

    def _run_match(self, sql: str, match: str, args: list) -> list:
        try:
            return self._con().execute(sql, (match, *args)).fetchall()
        except sqlite3.OperationalError:
            return []

    def lookup(self, codes: list[str]) -> list[LookupHit]:
        """Resolve each code: article (exact, prefix, * wildcard), offer id, shop URL, URL slug or a name."""
        return [self._lookup_one(c) for c in codes]

    def _lookup_one(self, code: str) -> LookupHit:
        raw = (code or "").strip()
        c = raw.lower()
        if not c:
            return LookupHit(code=code, status="not_found")

        def found(kind, offers, n=None, lines=None):
            return LookupHit(code=code, status="found", kind=kind, offers=offers[:10],
                             n_matched=n if n is not None else len(offers), lines=lines or [])

        m = re.fullmatch(r"(?:id\s*store\s*)?(\d+)", c)
        if m:
            o = self.get_offer(m.group(1))
            if o:
                return found("offer_id", [o])
        if c.startswith("http") or c.startswith("/") or "store.softline.ru" in c:
            hit = self._lookup_url(c)
            if hit:
                kind, offers, lines = hit
                return found(kind, offers, lines=lines)
        if "*" in c or "?" in c:
            pat = c.replace("[", "")
            offers = self._offers_where("vendor_code_lc GLOB ? OR url_code GLOB ?", (pat, pat), limit=200)
            if offers:
                return found("wildcard", offers)
        if re.fullmatch(r"[0-9a-z][0-9a-z\-_./]{2,}", c) and re.search(r"\d", c):
            offers = self._offers_where("vendor_code_lc=? OR url_code=?", (c, c))
            if offers:
                return found("article", offers)
            hi = c + "￿"
            offers = self._offers_where("(vendor_code_lc>=? AND vendor_code_lc<?) OR (url_code>=? AND url_code<?)",
                                        (c, hi, c, hi), limit=200)
            if offers:
                return found("prefix", offers)
        lines = self.search_lines(raw, limit=3)
        if lines:
            return LookupHit(code=code, status="found", kind="name", lines=lines, n_matched=len(lines))
        return LookupHit(code=code, status="not_found")

    def _lookup_url(self, c: str):
        offers = self._offers_where("url=?", (c,)) or self._offers_where("url=?", (c.rstrip("/") + "/",))
        if offers:
            return "url", offers, []
        path = re.sub(r"^https?://[^/]+", "", c).strip("/")
        segs = [s for s in path.split("/") if s]
        if not segs:
            return None
        vslug = segs[0]
        if len(segs) == 1:
            lines = self.search_lines(None, vendor=vslug, limit=5)
            return ("slug", [], lines) if lines else None
        tail = segs[1]
        m = re.search(r"-(\d+)$", tail)
        if m:
            o = self.get_offer(m.group(1))
            if o and (o.url.lower().find("/" + vslug + "/") >= 0):
                return "url", [o], []
        offers = self._offers_where("url_code=? AND vendor_slug=?", (tail, vslug))
        if offers:
            return "slug", offers, []
        words = re.sub(r"[-_]+", " ", tail)
        words = re.sub(r"\b\d+$", "", words).strip() or words
        lines = self.search_lines(words, vendor=vslug, limit=3)
        if lines:
            return "slug", [], lines
        return None

    def line_variants(self, line_id: str, **slots) -> VariantMatrix:
        return _line_variants(self, line_id, **slots)

    def pick_offer(self, line_id: str, *, quantity: int | None = None, **slots) -> PickResult:
        return _pick_offer(self, line_id, quantity=quantity, **slots)

    def analogs(self, line_id: str, *, russian_only: bool = False, limit: int = 5) -> list[LineHit]:
        """Lines that serve the same need: same categories + categories of the needs that hold them."""
        from .needs import need_keywords, related_categories

        line = self.get_line(line_id)
        if not line:
            return []
        con = self._con()
        own = [r[0] for r in con.execute("SELECT category_id FROM line_categories WHERE line_id=?", (line_id,))]
        rel = related_categories(own)
        cats = list(dict.fromkeys(own + rel))
        if not cats:
            return []
        cols = ", ".join("l." + c.strip() for c in _LINE_COLS.split(","))
        sql = (f"SELECT DISTINCT {cols}, l.boost, lc.category_id FROM lines l JOIN line_categories lc ON lc.line_id=l.line_id "
               f"WHERE lc.category_id IN ({','.join('?' * len(cats))}) AND l.vendor<>?")
        args: list = [*cats, line.vendor]
        if russian_only:
            sql += " AND l.is_russian=1"
        rows = con.execute(sql, args).fetchall()
        own_words = {t[:5] for t in tokens(line.title) if len(t) >= 4}
        kws = [k.lower() for k in need_keywords(own)]
        best: dict[str, tuple[float, tuple]] = {}
        for r in rows:
            toks = tokens(r[1] + " " + r[2])
            words = {t[:5] for t in toks if len(t) >= 4}
            low = (r[1] + " " + r[2]).lower()
            kw = sum(1 for k in kws if k in low)
            s = r[11] + 2.0 * len(own_words & words) + 4.0 * min(kw, 2) + (2.0 if r[12] in own else 0.0)
            if r[0] not in best or s > best[r[0]][0]:
                best[r[0]] = (s, r, kw)
        cands = list(best.values())
        if any(x[2] > 0 for x in cands):
            # Keep only lines that carry a keyword of the need (a mail server for a mail server).
            cands = [x for x in cands if x[2] > 0]
        top = sorted(cands, key=lambda x: -x[0])[:limit]
        return [self._line_hit(r[:11], s) for s, r, _ in top]

    def need_categories(self, text: str) -> list[NeedHit]:
        from .needs import match_needs

        return match_needs(text, self)
