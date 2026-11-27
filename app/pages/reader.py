"""ProductPages: polite, cached reader of public product pages of store.softline.ru.

    pages = ProductPages()                      # cache in var/pages.sqlite
    page = pages.get("https://store.softline.ru/kaspersky/kl4867lakds-4845/")
    page.facts(); page.answer_snippets("как лицензируется?")

* Allow-list: https://store.softline.ru/<path> only (see check_url). The URL can come
  from a model tool call, so everything else is refused before any network use.
* Politeness: plain GET, browser-like User-Agent, at most 1 request per second in the
  process (shared by all instances, sync and async), no cookies kept, no query string sent.
* One offer = up to 2 requests: the offer page and its product family page (the last
  breadcrumb), which holds the tab «Схемы лицензирования». Family pages are cached on
  their own, so offers of one family share one fetch.
* Cache: SQLite table `pages` (url, kind, fetched_at, status, sha256, data). A fresh row
  (younger than max_age_hours) is returned with no request. A 404 is cached too.
* Failure (timeout, network error, 5xx, parse error): the stale cached copy with
  stale=True when there is one, else None. get/aget never raise.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import sqlite3
import threading
import time
from datetime import datetime, timezone
from urllib.parse import urljoin, urlsplit

import httpx

from app.pages.models import ProductPage
from app.pages.parse import merge, parse_family, parse_offer

log = logging.getLogger(__name__)

HOST = "store.softline.ru"
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0 Safari/537.36"
)
HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/xhtml+xml",
    "Accept-Language": "ru-RU,ru;q=0.9",
}
MAX_BYTES = 6_000_000  # the largest family page seen is 1.7 MB
_PATH_OK = re.compile(r"^/[A-Za-z0-9_\-./]*$")


# --------------------------------------------------------------------------- allow-list
def check_url(url: object) -> str:
    """Return the canonical URL (no query, no fragment) or raise ValueError.

    Accepts only https://store.softline.ru/<path>. Refuses other hosts and look-alikes,
    IP literals, other schemes, any port, credentials, encoded or dot-dot paths.
    """
    if not isinstance(url, str) or not url or len(url) > 512:
        raise ValueError("url must be a non-empty string up to 512 chars")
    if any(c.isspace() or ord(c) < 32 or c == "\\" for c in url):
        raise ValueError("url has whitespace, control chars or a backslash")
    parts = urlsplit(url)
    if parts.scheme != "https":
        raise ValueError("only https is allowed")
    # netloc must be exactly the host: this refuses user:pass@, :port, IPs, look-alikes.
    if parts.netloc.lower() != HOST:
        raise ValueError(f"only {HOST} is allowed")
    path = parts.path or "/"
    if not _PATH_OK.match(path) or "/../" in path + "/" or "/./" in path + "/" or "//" in path:
        raise ValueError("path is not a plain product path")
    return f"https://{HOST}{path}"


def is_allowed_url(url: object) -> bool:
    try:
        check_url(url)
        return True
    except ValueError:
        return False


# --------------------------------------------------------------------------- throttle
class _Throttle:
    """Process-wide slot reservation: one request per min_interval seconds."""

    def __init__(self):
        self._lock = threading.Lock()
        self._next = 0.0

    def reserve(self, interval: float) -> float:
        with self._lock:
            now = time.monotonic()
            slot = max(now, self._next)
            self._next = slot + interval
            return slot - now

    def wait(self, interval: float) -> None:
        d = self.reserve(interval)
        if d > 0:
            time.sleep(d)

    async def await_(self, interval: float) -> None:
        d = self.reserve(interval)
        if d > 0:
            await asyncio.sleep(d)


THROTTLE = _Throttle()


class _Fail(Exception):
    pass


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds")


# --------------------------------------------------------------------------- reader
class ProductPages:
    def __init__(
        self,
        cache_path: str | os.PathLike = "var/pages.sqlite",
        *,
        timeout_s: float = 6.0,
        retries: int = 1,
        min_interval_s: float = 1.0,
        max_requests: int | None = None,
        follow_family: bool = True,
        transport: httpx.BaseTransport | None = None,
        async_transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.cache_path = str(cache_path)
        self.timeout_s = timeout_s
        self.retries = retries
        self.min_interval_s = min_interval_s
        self.max_requests = max_requests
        self.follow_family = follow_family
        self._transport = transport
        self._async_transport = async_transport
        self.requests_made = 0
        self._why: dict[str, str | None] = {}  # canonical URL → reason of the last miss (see unavailable_reason)
        self._db_lock = threading.Lock()
        d = os.path.dirname(self.cache_path)
        if d:
            os.makedirs(d, exist_ok=True)
        self._db = sqlite3.connect(self.cache_path, check_same_thread=False)
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS pages (url TEXT PRIMARY KEY, kind TEXT NOT NULL, "
            "fetched_at REAL NOT NULL, status INTEGER NOT NULL, sha256 TEXT, data TEXT)"
        )
        self._db.commit()

    # ------------------------------------------------------------------ cache
    def _row(self, url: str) -> tuple | None:
        """(fetched_at, status, sha256, data, kind) or None."""
        with self._db_lock:
            return self._db.execute(
                "SELECT fetched_at, status, sha256, data, kind FROM pages WHERE url=?", (url,)
            ).fetchone()

    def _put(self, url: str, kind: str, status: int, body: bytes | None, data: dict | None, ts: float):
        sha = hashlib.sha256(body).hexdigest() if body else None
        js = json.dumps(data, ensure_ascii=False, default=str) if data is not None else None
        with self._db_lock:
            self._db.execute(
                "INSERT OR REPLACE INTO pages (url, kind, fetched_at, status, sha256, data) VALUES (?,?,?,?,?,?)",
                (url, kind, ts, status, sha, js),
            )
            self._db.commit()

    @staticmethod
    def _fresh(row, max_age_hours: float) -> bool:
        return row is not None and (time.time() - row[0]) < max_age_hours * 3600

    @staticmethod
    def _page_from_row(row, url: str, *, stale: bool = False) -> ProductPage | None:
        """The cached page. A row of kind `family` written before 2026-11-27 holds only the family
        fields (no url, no title): it is built into a page with the URL of the row. Never raises."""
        if row is None or row[1] != 200 or not row[3]:
            return None
        try:
            data = json.loads(row[3])
            if not isinstance(data, dict):
                return None
            if not data.get("url"):
                data = {k: v for k, v in data.items() if k in ProductPage.model_fields}
                data["url"] = url
                data.setdefault("family_url", url)
                if data.get("licensing_rules"):
                    data.setdefault("licensing_url", url)
                data.setdefault("fetched_at", _iso(row[0]))
            page = ProductPage.model_validate(data)
        except Exception as e:  # noqa: BLE001  a bad cache row is a miss, not a crash
            log.info("pages: cached row of %s does not validate: %s", url, type(e).__name__)
            return None
        return page.model_copy(update={"stale": stale}) if stale else page

    @staticmethod
    def _legacy_family(row) -> bool:
        """A family row with no page fields (older format): a direct get refetches it for the title."""
        if row is None or row[1] != 200 or not row[3] or (len(row) > 4 and row[4] != "family"):
            return False
        try:
            return not json.loads(row[3]).get("url")
        except (ValueError, AttributeError):
            return False

    # ------------------------------------------------------------------ fetch (sync)
    def _budget_ok(self) -> bool:
        return self.max_requests is None or self.requests_made < self.max_requests

    def _fetch(self, url: str) -> tuple[int, bytes]:
        last: Exception | None = None
        for attempt in range(self.retries + 1):
            if not self._budget_ok():
                raise _Fail("request budget reached")
            try:
                status, body = self._fetch_once(url)
                if status >= 500:
                    last = _Fail(f"HTTP {status}")
                    continue
                return status, body
            except (httpx.HTTPError, _Fail, OSError) as e:
                last = e
        raise _Fail(str(last))

    def _fetch_once(self, url: str, hops: int = 2) -> tuple[int, bytes]:
        THROTTLE.wait(self.min_interval_s)
        self.requests_made += 1
        deadline = time.monotonic() + self.timeout_s
        with httpx.Client(
            transport=self._transport, headers=HEADERS, timeout=self.timeout_s, follow_redirects=False
        ) as c:
            with c.stream("GET", url) as r:
                if r.status_code in (301, 302, 303, 307, 308) and hops > 0:
                    nxt = check_url(urljoin(url, r.headers.get("location", "")))
                    return self._fetch_once(nxt, hops - 1)
                buf = bytearray()
                for chunk in r.iter_bytes():
                    buf += chunk
                    if time.monotonic() > deadline:
                        raise _Fail("total timeout")
                    if len(buf) > MAX_BYTES:
                        raise _Fail("page too large")
                return r.status_code, bytes(buf)

    # ------------------------------------------------------------------ fetch (async)
    async def _afetch(self, url: str) -> tuple[int, bytes]:
        last: Exception | None = None
        for attempt in range(self.retries + 1):
            if not self._budget_ok():
                raise _Fail("request budget reached")
            try:
                status, body = await asyncio.wait_for(self._afetch_once(url), self.timeout_s)
                if status >= 500:
                    last = _Fail(f"HTTP {status}")
                    continue
                return status, body
            except (httpx.HTTPError, _Fail, OSError, asyncio.TimeoutError) as e:
                last = e
        raise _Fail(str(last))

    async def _afetch_once(self, url: str, hops: int = 2) -> tuple[int, bytes]:
        await THROTTLE.await_(self.min_interval_s)
        self.requests_made += 1
        async with httpx.AsyncClient(
            transport=self._async_transport, headers=HEADERS, timeout=self.timeout_s, follow_redirects=False
        ) as c:
            async with c.stream("GET", url) as r:
                if r.status_code in (301, 302, 303, 307, 308) and hops > 0:
                    nxt = check_url(urljoin(url, r.headers.get("location", "")))
                    return await self._afetch_once(nxt, hops - 1)
                buf = bytearray()
                async for chunk in r.aiter_bytes():
                    buf += chunk
                    if len(buf) > MAX_BYTES:
                        raise _Fail("page too large")
                return r.status_code, bytes(buf)

    # ------------------------------------------------------------------ assemble
    def _store_family(self, fam_url: str, status: int, body: bytes, ts: float) -> dict | None:
        """Store the family page as a whole page (title, buyer, delivery and the family tabs), so that a
        client who opens the family URL itself gets a page too. The family fields win over the offer-style
        parse, so offers merge the same licensing, description and compare table as before."""
        if status != 200:
            self._put(fam_url, "family", status, body, None, ts)
            return None
        html = body.decode("utf-8", "replace")
        data = family_page_data(html, fam_url)
        data.update(fetched_at=_iso(ts), http_status=status)
        try:
            data = ProductPage.model_validate(data).model_dump(mode="json")
        except Exception as e:  # noqa: BLE001  keep the family fields even if the page fields fail
            log.info("pages: family page %s does not validate: %s", fam_url, type(e).__name__)
            data = parse_family(html)
        self._put(fam_url, "family", status, body, data, ts)
        return data

    def _family_from_cache(self, fam_url: str, max_age_hours: float) -> tuple[bool, dict | None]:
        row = self._row(fam_url)
        if self._fresh(row, max_age_hours):
            return True, (json.loads(row[3]) if row[3] else None)
        return False, (json.loads(row[3]) if row and row[3] else None)

    def _finish(self, url: str, status: int, body: bytes, family: dict | None, ts: float) -> ProductPage | None:
        if status != 200:
            self._put(url, "offer", status, body, None, ts)
            return None
        try:  # the VAT of the offer (hasVat, vatPercents of its product object) for the КП; never breaks a read
            from app.pages.vat import VatCache  # noqa: PLC0415
            VatCache(self.cache_path).store_page(url, body.decode("utf-8", "replace"))
        except Exception as e:  # noqa: BLE001
            log.info("pages: vat of %s not stored: %s", url, type(e).__name__)
        offer = parse_offer(body.decode("utf-8", "replace"), url)
        fam_url = offer.get("family_url")
        fam = parse_family(body.decode("utf-8", "replace")) if not fam_url else {}
        if not fam_url and (fam.get("licensing_rules") or fam.get("versions_compare") or not offer.get("article")):
            # The URL is itself a family page (own licensing or compare tab, or no article): its tabs win.
            data = family_page_data(body.decode("utf-8", "replace"), url, offer)
        else:
            data = merge(offer, family, fam_url)
        data.update(fetched_at=_iso(ts), http_status=status)
        page = ProductPage.model_validate(data)
        self._put(url, "offer", status, body, page.model_dump(mode="json"), ts)
        return page

    # ------------------------------------------------------------------ public
    def get(self, url: str, *, max_age_hours: int = 24) -> ProductPage | None:
        try:
            canon = check_url(url)
        except ValueError as e:
            log.info("pages: refused url %r: %s", url, e)
            self._why[str(url)[:512]] = "refused_url"
            return None
        row = None
        try:
            row = self._row(canon)
            if self._fresh(row, max_age_hours) and not self._legacy_family(row):
                page = self._page_from_row(row, canon)
                self._why[canon] = None if page else ("not_found" if row[1] == 404 else "no_page")
                return page
            status, body = self._fetch(canon)
            ts = time.time()
            family = None
            if status == 200 and self.follow_family:
                fam_url = parse_offer_family_url(body, canon)
                if fam_url:
                    fresh, family = self._family_from_cache(fam_url, max_age_hours)
                    if not fresh:
                        try:
                            fs, fb = self._fetch(fam_url)
                            family = self._store_family(fam_url, fs, fb, time.time())
                        except Exception as e:  # noqa: BLE001  family is optional; keep the stale copy if any
                            log.info("pages: family fetch failed %s: %s", fam_url, e)
            page = self._finish(canon, status, body, family, ts)
            self._why[canon] = None if page else ("not_found" if status == 404 else f"http_{status}")
            return page
        except Exception as e:
            log.info("pages: fetch failed %s: %s", canon, e)
            fresh = self._fresh(row, max_age_hours)
            page = self._page_from_row(row, canon, stale=not fresh)
            self._why[canon] = None if page else "fetch_failed"
            return page

    async def aget(self, url: str, *, max_age_hours: int = 24) -> ProductPage | None:
        try:
            canon = check_url(url)
        except ValueError as e:
            log.info("pages: refused url %r: %s", url, e)
            self._why[str(url)[:512]] = "refused_url"
            return None
        row = None
        try:
            row = self._row(canon)
            if self._fresh(row, max_age_hours) and not self._legacy_family(row):
                page = self._page_from_row(row, canon)
                self._why[canon] = None if page else ("not_found" if row[1] == 404 else "no_page")
                return page
            status, body = await self._afetch(canon)
            ts = time.time()
            family = None
            if status == 200 and self.follow_family:
                fam_url = parse_offer_family_url(body, canon)
                if fam_url:
                    fresh, family = self._family_from_cache(fam_url, max_age_hours)
                    if not fresh:
                        try:
                            fs, fb = await self._afetch(fam_url)
                            family = self._store_family(fam_url, fs, fb, time.time())
                        except Exception as e:
                            log.info("pages: family fetch failed %s: %s", fam_url, e)
            page = self._finish(canon, status, body, family, ts)
            self._why[canon] = None if page else ("not_found" if status == 404 else f"http_{status}")
            return page
        except Exception as e:
            log.info("pages: fetch failed %s: %s", canon, e)
            fresh = self._fresh(row, max_age_hours)
            page = self._page_from_row(row, canon, stale=not fresh)
            self._why[canon] = None if page else "fetch_failed"
            return page

    def unavailable_reason(self, url: str) -> str | None:
        """Why the last get/aget of this URL returned None: refused_url, not_found, http_<n>, fetch_failed,
        no_page. None when the last call returned a page or the URL was not asked."""
        try:
            key = check_url(url)
        except ValueError:
            key = str(url)[:512]
        return self._why.get(key)

    def read(self, url: str, *, max_age_hours: int = 24) -> dict:
        """get() as a result for a tool: {"available": True, "page": ProductPage} or
        {"available": False, "reason": ...}. The reason is for the log, not for the client."""
        page = self.get(url, max_age_hours=max_age_hours)
        if page is not None:
            return {"available": True, "page": page}
        return {"available": False, "reason": self.unavailable_reason(url) or "no_page"}

    async def aread(self, url: str, *, max_age_hours: int = 24) -> dict:
        page = await self.aget(url, max_age_hours=max_age_hours)
        if page is not None:
            return {"available": True, "page": page}
        return {"available": False, "reason": self.unavailable_reason(url) or "no_page"}

    def close(self) -> None:
        with self._db_lock:
            self._db.close()


def family_page_data(html: str, url: str, offer: dict | None = None) -> dict:
    """A family page as page data: the offer-style parse (title, vendor, buyer, delivery, price block)
    with the family tabs (licensing, description, compare table, requirements, FAQ) on top."""
    data = dict(offer) if offer is not None else parse_offer(html, url)
    data["url"] = url
    data["family_url"] = url
    fam = parse_family(html)
    for k, v in fam.items():
        data[k] = v
    if fam.get("licensing_rules"):
        data["licensing_url"] = url
    return data


def parse_offer_family_url(body: bytes, url: str) -> str | None:
    """Cheap pass: the family URL from the breadcrumbs, checked by the allow-list."""
    from app.pages.dom import parse_html
    from app.pages.parse import breadcrumbs, family_url_for

    text = body.decode("utf-8", "replace")
    i = text.find('class="b-breadcrumbs__list"')
    if i < 0:
        return None
    j = text.find("</ul>", i)
    root = parse_html('<ul class="b-breadcrumbs__list"' + text[i + len('class="b-breadcrumbs__list"'): j + 5])
    fam = family_url_for(url, breadcrumbs(root))
    return fam if fam and is_allowed_url(fam) else None
