"""Read API of the catalog (module A). Pure Python + SQLite, no model."""
from __future__ import annotations

import json
import re
import sqlite3
import threading
from decimal import Decimal

from .models import Category, LineHit, LookupHit, NeedHit, Offer, PickResult, VariantMatrix
from .names import BUYER_NOTES
from .search import GENERIC, SOFT, Speller, build_match, cyr2lat, fix_lookalikes, lat2cyr, query_tokens, tokens
from .variants import line_variants as _line_variants
from .variants import DEFAULTS, _apply_slots, _distinct, _match, _norm_slot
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
        for r in rows:
            boost, bm = r[-2], r[-1] / top_bm * 10.0
            title_toks = tokens(r[1])
            cover = _cover(toks, title_toks)
            if or_mode and cover < 0.5:
                continue
            extra = len([t for t in title_toks if t not in GENERIC]) - len(toks)
            s = -bm + boost + 4.0 * cover - 0.15 * max(0, extra)
            joined, qj = "".join(title_toks), "".join(toks)
            if joined == qj:
                s += 4.0
            elif " ".join(title_toks).startswith(qn) or joined.startswith(qj):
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
                kind, offers, lines = hit
                return found(kind, offers, lines=lines)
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
        if lines:
            return LookupHit(code=code, status="found", kind="name", lines=lines, n_matched=len(lines))
        offers = self._offers_by_name(raw)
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
        args = tuple(f"%{t[:max(3, len(t) - 2)] if len(t) > 5 else t}%" for t in toks)
        offers = self._offers_where(where, args, limit=200)
        offers.sort(key=lambda o: (o.price is None, not o.available))
        return offers[:limit]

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
        rows = self._con().execute(f"SELECT {_LINE_COLS} FROM lines WHERE family_id=? ORDER BY n_available DESC, n_offers DESC",
                                   (line.family_id,)).fetchall()
        return [self._line_hit(r) for r in rows]

    def family_variants(self, family_or_line_id: str, **slots) -> VariantMatrix:
        """Variant matrix over ALL offers of a family (family_id or any line_id of it); line = the biggest line,
        lines_used = the lines that still hold offers after the slots."""
        from .variants import ASK_ORDER, _by_quantity, _open_dims, _rank

        con = self._con()
        fam = family_or_line_id
        r = con.execute("SELECT family_id FROM lines WHERE line_id=?", (fam,)).fetchone()
        if r:
            fam = r[0]
        lids = [x[0] for x in con.execute("SELECT line_id FROM lines WHERE family_id=? ORDER BY n_offers DESC", (fam,))]
        if not lids:
            raise KeyError(family_or_line_id)
        offers = [o for lid in lids for o in self._offers_of(lid)]
        rem, failed, fval, fvals = _apply_slots(offers, slots)
        q = slots.get("quantity")
        if not failed and q:
            sel, _, _ = _by_quantity(rem, int(q))
            rem = sel or rem
        used = list(dict.fromkeys(o.line_id for o in rem))
        return VariantMatrix(line=self.get_line(used[0] if used else lids[0]),
                             dimensions={d: _distinct(rem, d) for d in ASK_ORDER},
                             open_slots=[] if failed else _open_dims(rem),
                             offers=sorted(rem, key=_rank, reverse=True)[:12] if len(rem) <= 40 else [],
                             n_offers=len(rem), n_priced=sum(1 for o in rem if o.price is not None),
                             status="no_match" if failed else "ok", nearest={failed: fvals} if failed else {},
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
        for k, v in DEFAULTS.items():
            if s.get(k) is not None:
                continue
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
                      text: str | None = None, **slots) -> list[PickResult]:
        """Top n priced, available lines of DIFFERENT vendors for a need (or different tiers of one vendor when
        only one vendor has priced offers), each priced for the quantity with the standard defaults.
        text = the client's words («exchange», «для серверов»): lines that hold them rank first; without it,
        narrow special products (storage, virtual, mobile, gateways) rank last."""
        if not category_ids:
            return []
        con = self._con()
        cols = ", ".join("l." + c.strip() for c in _LINE_COLS.split(","))
        rows = con.execute(
            f"SELECT DISTINCT {cols}, l.boost, l.aliases FROM lines l JOIN line_categories lc ON lc.line_id=l.line_id "
            f"WHERE lc.category_id IN ({','.join('?' * len(category_ids))}) AND l.n_priced>0 AND l.n_available>0",
            [int(c) for c in category_ids]).fetchall()
        want = {t[:5] for t in query_tokens(text or "") if len(t) >= 3}

        def score(r) -> float:
            title = r[1]
            sc = r[_NL] + _known_bonus(title, r[2])
            if want:
                have = {t[:5] for t in tokens(title + " " + (r[_NL + 1] or ""))}
                sc += 5.0 * len(want & have)
            if _NICHE.search(title) and not (want and want & {t[:5] for t in tokens(title)}):
                sc -= 6.0
            return sc

        ranked = sorted(rows, key=lambda r: -score(r))
        out: list[PickResult] = []
        spare: list[PickResult] = []
        vendors: set[str] = set()
        for r in ranked[:40]:
            if len(out) >= n:
                break
            res = self.auto_pick(r[0], quantity, **slots)
            if res.status != "exact":
                continue
            if quantity and res.covers and res.covers > max(2 * quantity, quantity + 20):
                continue  # a pack far above the need («на 1000» for 50 seats) is not a proposal
            if r[2] in vendors:
                spare.append(res)
                continue
            vendors.add(r[2])
            out.append(res)
        for res in spare:
            if len(out) >= n:
                break
            if all(res.total != x.total for x in out):
                out.append(res)
        return out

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


_NICHE = re.compile(r"виртуальн|облачн|cloud|систем\w* хранени|для серверов|файловых серверов|mobile|мобильн|шлюз|gateway|"
                    r"sharepoint|банкомат|atm|embedded|встраиваем|for desktops|для mac|linux|scada|ics|industrial|"
                    r"targeted|sandbox|anti targeted|edr|xdr|mdr|threat|private security network", re.I)


def _classes(text: str) -> set[str]:
    return {k for k, rx in _CLASS_RX.items() if rx.search(text or "")}


def _known_bonus(title: str, vendor: str) -> float:
    return 3.0 if _KNOWN.search(f"{title} {vendor}") else 0.0
