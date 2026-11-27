"""VAT of an offer from its product page on store.softline.ru (organizer, task chat 2026-11-27: «в карточке есть
указание НДС»).

The page source holds a flat JSON object per product: `"product": {"id": 4857, ..., "vatPercents": 22, "hasVat":
false}` for the offer itself, and more objects of the same shape under "upsale" (other offers). `hasVat` says whether
the price holds VAT, `vatPercents` gives the rate. Only the object of the offer's own id counts.

- `vat_from_page_html(html, offer_id)`: pure parse, (has_vat, percents) or None.
- `VatCache(path)`: table `vat` in the page cache (var/pages.sqlite). The page reader writes a row each time it fetches
  an offer page; the КП reads it.
- `lookup_vat(urls, cache, budget_s)`: the КП step. Cache first; then ONE GET per missing offer, all in parallel, inside
  a total budget. A miss, an error or a timeout = unknown (None). Never raises, never waits past the budget.
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait

import httpx

log = logging.getLogger(__name__)

Vat = tuple[bool, int]
_OBJ = re.compile(r'\{[^{}]*"hasVat"[^{}]*\}')
_PRODUCT_KEY = re.compile(r'"product"\s*:\s*$')
_URL_ID = re.compile(r"-(\d+)/?$")
MAX_AGE_S = 7 * 24 * 3600  # the VAT of an offer changes far less often than its price
MAX_BYTES = 6_000_000


def offer_id_from_url(url: str | None) -> str | None:
    """«https://store.softline.ru/kaspersky/kl4867laqfs-4857/» → «4857» (the offer id of the feed)."""
    m = _URL_ID.search((url or "").split("?")[0])
    return m.group(1) if m else None


def _vat_of(obj: dict) -> Vat | None:
    has, pct = obj.get("hasVat"), obj.get("vatPercents")
    if not isinstance(has, bool) or isinstance(pct, bool) or not isinstance(pct, int) or not 0 <= pct <= 30:
        return None
    return has, pct


def vat_from_page_html(html: str, offer_id: str | int | None = None) -> Vat | None:
    """(has_vat, percents) of the offer's own product object, or None.

    With offer_id: every object with that id (or sku) must agree, else None. With no offer_id: the object under the
    key "product" (the main product of the page). Missing or malformed fields: None."""
    if not html:
        return None
    found: list[tuple[bool, dict]] = []
    for m in _OBJ.finditer(html):
        try:
            obj = json.loads(m.group(0))
        except ValueError:
            continue
        if isinstance(obj, dict):
            found.append((bool(_PRODUCT_KEY.search(html[max(0, m.start() - 40): m.start()])), obj))
    if offer_id is not None:
        oid = str(offer_id).strip()
        own = [o for _, o in found if oid and oid in (str(o.get("id", "")), str(o.get("sku", "")))]
    else:
        own = [o for is_main, o in found if is_main]
    vats = {_vat_of(o) for o in own}
    if len(vats) != 1:
        return None
    return vats.pop()


class VatCache:
    """Rows (url, offer_id, fetched_at, has_vat, percents) in the page cache file. Never raises."""

    def __init__(self, path: str):
        self.path = path
        self._lock = threading.Lock()
        try:
            with self._con() as con:
                con.execute("CREATE TABLE IF NOT EXISTS vat (url TEXT PRIMARY KEY, offer_id TEXT, "
                            "fetched_at REAL NOT NULL, has_vat INTEGER NOT NULL, percents INTEGER NOT NULL)")
        except sqlite3.Error as e:
            log.info("vat cache %s: %s", path, e)

    def _con(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=0.5)

    def get(self, url: str, max_age_s: float = MAX_AGE_S) -> Vat | None:
        try:
            with self._lock, self._con() as con:
                row = con.execute("SELECT fetched_at, has_vat, percents FROM vat WHERE url=?", (url,)).fetchone()
        except sqlite3.Error:
            return None
        if not row or time.time() - row[0] > max_age_s:
            return None
        return bool(row[1]), int(row[2])

    def put(self, url: str, vat: Vat) -> None:
        try:
            with self._lock, self._con() as con:
                con.execute("INSERT OR REPLACE INTO vat (url, offer_id, fetched_at, has_vat, percents) "
                            "VALUES (?,?,?,?,?)", (url, offer_id_from_url(url), time.time(), int(vat[0]), int(vat[1])))
        except sqlite3.Error as e:
            log.info("vat cache write %s: %s", url, e)

    def store_page(self, url: str, html: str) -> Vat | None:
        """Parse the offer page and keep its VAT (the reader calls this on each fetched offer page)."""
        vat = vat_from_page_html(html, offer_id_from_url(url))
        if vat is not None:
            self.put(url, vat)
        return vat


def _fetch_vat(url: str, deadline: float, cache: VatCache, transport: httpx.BaseTransport | None) -> Vat | None:
    """One GET of the offer page, no retry, no redirect. Stores the VAT in the cache even after the КП gave up."""
    from app.pages.reader import HEADERS, THROTTLE  # noqa: PLC0415  (same politeness as the reader)

    left = deadline - time.monotonic()
    if left <= 0 or THROTTLE.reserve(1.0) > left:  # no slot inside the budget: unknown, no request
        return None
    timeout = max(0.2, left)
    with httpx.Client(transport=transport, headers=HEADERS, timeout=timeout, follow_redirects=False) as c:
        with c.stream("GET", url) as r:
            if r.status_code != 200:
                return None
            buf = bytearray()
            for chunk in r.iter_bytes():
                buf += chunk
                if len(buf) > MAX_BYTES or time.monotonic() > deadline + 8.0:  # a slow page never holds a worker
                    return None
    return cache.store_page(url, bytes(buf).decode("utf-8", "replace"))


_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="kp-vat")


def lookup_vat(urls: dict[str, str | None], cache: VatCache, *, budget_s: float = 1.5, fetch: bool = True,
               transport: httpx.BaseTransport | None = None) -> dict[str, Vat | None]:
    """{offer_id: (has_vat, percents) or None} for {offer_id: offer page URL}. Cache first; then one fetch per missing
    offer, in parallel, all inside budget_s. Returns by the budget even when a fetch hangs (it ends in the background
    and fills the cache for the next КП)."""
    from app.pages.reader import is_allowed_url  # noqa: PLC0415

    out: dict[str, Vat | None] = {}
    todo: dict[str, str] = {}
    for oid, url in urls.items():
        out[oid] = None
        if not url or not is_allowed_url(url):
            continue
        hit = cache.get(url)
        if hit is not None:
            out[oid] = hit
        elif fetch:
            todo[oid] = url
    if not todo:
        return out
    deadline = time.monotonic() + budget_s
    futs = {_POOL.submit(_fetch_vat, url, deadline, cache, transport): oid for oid, url in todo.items()}
    done, _ = wait(futs, timeout=max(0.0, deadline - time.monotonic()))
    for f in done:
        try:
            out[futs[f]] = f.result()
        except Exception as e:  # noqa: BLE001  a failed fetch = unknown VAT
            log.info("vat fetch failed: %s", type(e).__name__)
    return out
