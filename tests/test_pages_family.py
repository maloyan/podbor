"""Family product pages (the client sits on /<vendor>/<family>/): the reader returns a page, never raises.

Replay w9 (2026-11-27): 10 family URLs, 58 dialogs. The cached row of kind `family` held only the family
fields (no `url`), `ProductPage` validation failed and the agent said «карточку товара сейчас открыть не
удалось». Fixtures: the stored public pages in tests/fixtures/pages (fetched 2026-11-26). Offline.
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
import time

import httpx

from app.pages import ProductPages
from app.pages.parse import parse_family
from tests.test_pages_parse import FIX, INDEX, URL, fixture_transport

ASTRA_SE = "https://store.softline.ru/astralinux/astra-linux-special-edition/"
OFFICE_HS = "https://store.softline.ru/microsoft/microsoft-office-dlya-doma-i-ucheby-2024/"


def _down(calls: list | None = None) -> httpx.MockTransport:
    def handler(req):
        if calls is not None:
            calls.append(str(req.url))
        raise httpx.ConnectTimeout("down")

    return httpx.MockTransport(handler)


def _legacy_row(db, url: str, fixture: str, age_s: float = 0) -> None:
    """A family row in the format written before 2026-11-27: only the family fields, no url."""
    import gzip

    data = parse_family(gzip.decompress((FIX / fixture).read_bytes()).decode())
    pp = ProductPages(db, transport=_down(), min_interval_s=0)
    pp._put(url, "family", 200, b"x", data, time.time() - age_s)
    pp.close()


def test_legacy_family_row_gives_a_page_when_the_site_is_down(tmp_path):
    db = tmp_path / "c.sqlite"
    _legacy_row(db, ASTRA_SE, INDEX[ASTRA_SE])
    calls: list[str] = []
    page = ProductPages(db, transport=_down(calls), min_interval_s=0, retries=0).get(ASTRA_SE)
    assert page is not None and page.url == ASTRA_SE
    assert page.licensing_rules and page.licensing_url == ASTRA_SE
    assert not page.stale  # the row is young: a fresh copy, only the refresh for the title failed
    assert calls == [ASTRA_SE]


def test_legacy_family_row_is_upgraded_on_a_direct_get(tmp_path):
    db = tmp_path / "c.sqlite"
    _legacy_row(db, ASTRA_SE, INDEX[ASTRA_SE])
    pp = ProductPages(db, transport=fixture_transport(), min_interval_s=0)
    page = pp.get(ASTRA_SE)
    assert page.title == "Astra Linux Special Edition"
    assert page.buyer_text and "юридическим" in page.buyer_text
    # Second call: no request, same page.
    calls: list[str] = []
    pp2 = ProductPages(db, transport=fixture_transport(calls), min_interval_s=0)
    assert pp2.get(ASTRA_SE).title == page.title and calls == []


def test_family_row_from_an_offer_serves_the_family_url_with_no_request(tmp_path):
    db = tmp_path / "c.sqlite"
    calls: list[str] = []
    pp = ProductPages(db, transport=fixture_transport(calls), min_interval_s=0)
    offer = pp.get(URL["astra"])  # offer page + its family page (Astra SE)
    assert offer.licensing_rules and len(calls) == 2
    kind, data = sqlite3.connect(db).execute("SELECT kind, data FROM pages WHERE url=?", (ASTRA_SE,)).fetchone()
    assert kind == "family" and json.loads(data)["url"] == ASTRA_SE
    fam = pp.get(ASTRA_SE)
    assert len(calls) == 2  # served from the cache
    assert fam.title == "Astra Linux Special Edition" and fam.licensing_rules == offer.licensing_rules
    assert any(f.kind == "licensing" for f in fam.facts())


def test_direct_family_url_fetch(tmp_path):
    pp = ProductPages(tmp_path / "c.sqlite", transport=fixture_transport(), min_interval_s=0)
    page = pp.get(OFFICE_HS)
    assert page is not None and page.url == OFFICE_HS
    assert "Office 2024" in page.title
    assert page.versions_compare  # the family description tab


def test_async_family_url(tmp_path):
    db = tmp_path / "c.sqlite"
    _legacy_row(db, OFFICE_HS, INDEX[OFFICE_HS])
    pp = ProductPages(db, async_transport=_down(), min_interval_s=0, retries=0)
    page = asyncio.run(pp.aget(OFFICE_HS))
    assert page is not None and page.url == OFFICE_HS


def test_bad_cache_row_is_a_miss_not_a_crash(tmp_path):
    db = tmp_path / "c.sqlite"
    pp = ProductPages(db, transport=_down(), min_interval_s=0, retries=0)
    pp._put(ASTRA_SE, "offer", 200, b"x", {"url": ASTRA_SE, "price": "not a number"}, time.time())
    assert pp.get(ASTRA_SE) is None
    assert pp.read(ASTRA_SE) == {"available": False, "reason": "no_page"}


def test_read_gives_available_and_reason(tmp_path):
    pp = ProductPages(tmp_path / "c.sqlite", transport=fixture_transport(), min_interval_s=0)
    ok = pp.read(ASTRA_SE)
    assert ok["available"] is True and ok["page"].title
    missing = pp.read("https://store.softline.ru/astralinux/no-such-family/")
    assert missing == {"available": False, "reason": "not_found"}
    assert pp.read("https://evil.example/x/") == {"available": False, "reason": "refused_url"}
    down = ProductPages(tmp_path / "d.sqlite", transport=_down(), min_interval_s=0, retries=0)
    assert down.read(OFFICE_HS) == {"available": False, "reason": "fetch_failed"}
    r = asyncio.run(ProductPages(tmp_path / "e.sqlite", async_transport=_down(), min_interval_s=0,
                                 retries=0).aread(OFFICE_HS))
    assert r == {"available": False, "reason": "fetch_failed"}
