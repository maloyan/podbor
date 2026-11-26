"""ProductPages: host allow-list, cache, stale copy on failure, 404, async. Offline."""
from __future__ import annotations

import json
import sqlite3
import time

import httpx
import pytest

from app.pages import ProductPages, check_url, is_allowed_url
from tests.test_pages_parse import URL, fixture_transport

GOOD = [
    "https://store.softline.ru/kaspersky/kl4867lakds-4845/",
    "https://STORE.softline.ru/drweb/bbz-c-12m-5-a3-5314/",
    "https://store.softline.ru/kaspersky/kl4867lakds-4845/?utm_source=x#tab",
]
BAD = [
    "http://store.softline.ru/kaspersky/kl4867lakds-4845/",
    "ftp://store.softline.ru/x/",
    "file:///etc/passwd",
    "javascript:alert(1)",
    "https://softline.ru/kaspersky/",
    "https://store.softline.ru.evil.com/x/",
    "https://evilstore.softline.ru/x/",
    "https://store.softline.ru:8443/x/",
    "https://store.softline.ru:443/x/",
    "https://user:pass@store.softline.ru/x/",
    "https://store.softline.ru@evil.com/x/",
    "https://127.0.0.1/x/",
    "https://[::1]/x/",
    "https://10.0.0.1/kaspersky/",
    "https://store.softline.ru/../etc/passwd",
    "https://store.softline.ru/a/%2e%2e/b/",
    "https://store.softline.ru//evil.com/x",
    "https://store.softline.ru/a b/",
    "https://store.softline.ru\\@evil.com/",
    "//store.softline.ru/x/",
    "/kaspersky/x/",
    "",
    None,
    123,
    "https://store.softline.ru/" + "a" * 600,
]


@pytest.mark.parametrize("url", GOOD)
def test_allow_list_accepts(url):
    assert check_url(url).startswith("https://store.softline.ru/")
    assert "?" not in check_url(url) and "#" not in check_url(url)


@pytest.mark.parametrize("url", BAD)
def test_allow_list_refuses(url, tmp_path):
    assert not is_allowed_url(url)
    calls: list[str] = []
    pp = ProductPages(tmp_path / "c.sqlite", transport=fixture_transport(calls), min_interval_s=0)
    assert pp.get(url) is None
    assert calls == []  # refused before any request


def test_redirect_to_other_host_is_refused(tmp_path):
    def handler(req):
        return httpx.Response(302, headers={"location": "https://evil.example/x"})

    pp = ProductPages(tmp_path / "c.sqlite", transport=httpx.MockTransport(handler), min_interval_s=0)
    assert pp.get(URL["kes"]) is None


def test_cache_second_call_makes_no_request(tmp_path):
    calls: list[str] = []
    db = tmp_path / "c.sqlite"
    pp = ProductPages(db, transport=fixture_transport(calls), min_interval_s=0)
    p1 = pp.get(URL["kes"])
    assert len(calls) == 2  # offer page + family page
    p2 = pp.get(URL["kes"])
    assert len(calls) == 2 and p2 == p1
    # A new instance on the same file (a new run) reads the cache too.
    pp2 = ProductPages(db, transport=fixture_transport(calls), min_interval_s=0)
    assert pp2.get(URL["kes"]).licensing_rules == p1.licensing_rules
    assert len(calls) == 2
    row = sqlite3.connect(db).execute(
        "SELECT kind, status, length(sha256), data FROM pages WHERE url=?", (URL["kes"],)).fetchone()
    assert row[:3] == ("offer", 200, 64) and json.loads(row[3])["price"] == "7703.10"


def test_family_page_shared_between_offers(tmp_path):
    calls: list[str] = []
    pp = ProductPages(tmp_path / "c.sqlite", transport=fixture_transport(calls), min_interval_s=0)
    pp.get(URL["kes"])
    # Second offer of the same family, served from the same fixture HTML under another URL.
    other = "https://store.softline.ru/kaspersky/kl4867lamds-4846/"
    from tests.test_pages_parse import INDEX
    INDEX[other] = INDEX[URL["kes"]]
    try:
        p = pp.get(other)
    finally:
        del INDEX[other]
    assert p.licensing_rules and calls.count(
        "https://store.softline.ru/kaspersky/kaspersky-endpoint-security-dlya-biznesa-rasshirennyiy/") == 1


def test_stale_copy_on_failure(tmp_path):
    db = tmp_path / "c.sqlite"
    ProductPages(db, transport=fixture_transport(), min_interval_s=0).get(URL["r7"])
    # Age the row past max_age, then fail every request.
    con = sqlite3.connect(db)
    con.execute("UPDATE pages SET fetched_at = ?", (time.time() - 48 * 3600,))
    con.commit()

    def boom(req):
        raise httpx.ConnectTimeout("down")

    calls = []

    def counting(req):
        calls.append(1)
        return boom(req)

    pp = ProductPages(db, transport=httpx.MockTransport(counting), min_interval_s=0, retries=1)
    p = pp.get(URL["r7"], max_age_hours=24)
    assert p is not None and p.stale is True and p.request_price is True
    assert len(calls) == 2  # one try + one retry
    # No cached copy: None, never an exception.
    assert pp.get(URL["kes"]) is None


def test_5xx_then_ok_uses_retry(tmp_path):
    seq = []
    inner = fixture_transport()

    def handler(req):
        seq.append(1)
        if len(seq) == 1:
            return httpx.Response(503)
        return inner.handle_request(req)

    pp = ProductPages(tmp_path / "c.sqlite", transport=httpx.MockTransport(handler), min_interval_s=0)
    assert pp.get(URL["alt"]).price is not None


def test_404_returns_none_and_is_cached(tmp_path):
    calls: list[str] = []
    pp = ProductPages(tmp_path / "c.sqlite", transport=fixture_transport(calls), min_interval_s=0)
    url = "https://store.softline.ru/kaspersky/no-such-offer-1/"
    assert pp.get(url) is None
    assert pp.get(url) is None
    assert calls == [url]


def test_max_requests_budget(tmp_path):
    calls: list[str] = []
    pp = ProductPages(tmp_path / "c.sqlite", transport=fixture_transport(calls), min_interval_s=0, max_requests=1)
    p = pp.get(URL["kes"])  # offer fetched, family refused by the budget
    assert p is not None and p.licensing_rules is None and len(calls) == 1


def test_throttle_spacing(tmp_path):
    pp = ProductPages(tmp_path / "c.sqlite", transport=fixture_transport(), min_interval_s=0.2)
    t = time.monotonic()
    pp.get(URL["kes"])  # 2 requests
    pp.get(URL["alt"])  # 2 requests
    assert time.monotonic() - t >= 0.55


async def test_aget_matches_get(tmp_path):
    calls: list[str] = []

    async def handler(req):
        return fixture_transport(calls).handle_request(req)

    pp = ProductPages(tmp_path / "a.sqlite", async_transport=httpx.MockTransport(handler), min_interval_s=0)
    p = await pp.aget(URL["kes"])
    assert p.quantity_min == 10 and "по числу узлов" in p.licensing_rules
    assert await pp.aget("https://evil.com/x") is None
    again = await pp.aget(URL["kes"])
    assert again == p and len(calls) == 2


async def test_aget_timeout_gives_none(tmp_path):
    import asyncio

    async def slow(req):
        await asyncio.sleep(1)
        return httpx.Response(200, content=b"")

    pp = ProductPages(tmp_path / "a.sqlite", async_transport=httpx.MockTransport(slow),
                      min_interval_s=0, timeout_s=0.05, retries=1)
    assert await pp.aget(URL["kes"]) is None
