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
        with self._db_lock:
            return self._db.execute(
                "SELECT fetched_at, status, sha256, data FROM pages WHERE url=?", (url,)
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
    def _page_from_row(row, *, stale: bool = False) -> ProductPage | None:
        if row is None or row[1] != 200 or not row[3]:
            return None
        page = ProductPage.model_validate(json.loads(row[3]))
        return page.model_copy(update={"stale": stale}) if stale else page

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
        data = parse_family(body.decode("utf-8", "replace")) if status == 200 else None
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
        offer = parse_offer(body.decode("utf-8", "replace"), url)
        data = merge(offer, family, offer.get("family_url"))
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
            return None
        row = None
        try:
            row = self._row(canon)
            if self._fresh(row, max_age_hours):
                return self._page_from_row(row)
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
                        except Exception as e:  # family is optional; keep the stale copy if any
                            log.info("pages: family fetch failed %s: %s", fam_url, e)
            return self._finish(canon, status, body, family, ts)
        except Exception as e:
            log.info("pages: fetch failed %s: %s", canon, e)
            return self._page_from_row(row, stale=True)

    async def aget(self, url: str, *, max_age_hours: int = 24) -> ProductPage | None:
        try:
            canon = check_url(url)
        except ValueError as e:
            log.info("pages: refused url %r: %s", url, e)
            return None
        row = None
        try:
            row = self._row(canon)
            if self._fresh(row, max_age_hours):
                return self._page_from_row(row)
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
            return self._finish(canon, status, body, family, ts)
        except Exception as e:
            log.info("pages: fetch failed %s: %s", canon, e)
            return self._page_from_row(row, stale=True)

    def close(self) -> None:
        with self._db_lock:
            self._db.close()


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
