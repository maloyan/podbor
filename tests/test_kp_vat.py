"""VAT of the КП rows from the product cards (organizer, task chat 2026-11-27: «в карточке есть указание НДС»).

The page source has `"product": {"id": …, "vatPercents": 22, "hasVat": false}`. Known «без НДС» → the cell says it;
known VAT → the amount inside the line sum; unknown or late → the КП stays as before («НДС уточнит менеджер»)."""
import gzip
import re
import threading
import time
from datetime import date
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from pypdf import PdfReader

from app.api import deps
from app.kp.kp import KPItem, build_kp
from app.pages.vat import VatCache, lookup_vat, offer_id_from_url, vat_from_page_html

D = Decimal
PAGES = Path(__file__).parent / "fixtures" / "pages"
SAVED_4857 = Path("/private/tmp/claude-501/-Users-narek-sideprojects/f2a31ef9-1a5e-449c-bb29-0cceb76b62be/"
                  "scratchpad/kimg/page.html")
URL_4845 = "https://store.softline.ru/kaspersky/kl4867lakds-4845/"
URL_MS = "https://store.softline.ru/microsoft/ep2-06797-473568/"


def _page(name: str) -> str:
    return gzip.decompress((PAGES / f"{name}.html.gz").read_bytes()).decode("utf-8")


def _text(path) -> str:
    return re.sub(r"\s+", " ", "\n".join(p.extract_text() for p in PdfReader(str(path)).pages).replace("\xa0", " "))


def _obj(oid, has, pct, sku=None):
    s = f'{{"id": {oid}, "type": "software", "vatPercents": {pct}, "hasVat": {str(has).lower()}'
    return s + (f', "sku": "{sku}"' if sku else "") + "}"


# ------------------------------------------------------------------ parser
def test_offer_id_from_url():
    assert offer_id_from_url(URL_4845) == "4845"
    assert offer_id_from_url("https://store.softline.ru/kaspersky/kl4867laqfs-4857") == "4857"
    assert offer_id_from_url("https://store.softline.ru/kaspersky/family/") is None


def test_real_page_without_vat():
    h = _page("kes_band")  # software licence: the main object and two upsale objects, all hasVat false, 22
    assert vat_from_page_html(h, "4845") == (False, 22)
    assert vat_from_page_html(h) == (False, 22)  # no id: the object under "product"
    assert vat_from_page_html(h, "298278") == (False, 22)  # an upsale offer is found by its own id
    assert vat_from_page_html(h, "999") is None  # not the offer of this page


def test_real_page_with_vat():
    assert vat_from_page_html(_page("ms_office_home"), "473568") == (True, 22)


@pytest.mark.skipif(not SAVED_4857.exists(), reason="saved page of offer 4857 not on this machine")
def test_saved_example_4857():
    assert vat_from_page_html(SAVED_4857.read_text(encoding="utf-8"), "4857") == (False, 22)


def test_synthetic_variants():
    assert vat_from_page_html(f'"product": {_obj(7, True, 22)}', "7") == (True, 22)
    assert vat_from_page_html('"product": {"id": 7, "price": "10"}', "7") is None  # no fields
    assert vat_from_page_html('"product": {"id": 7, "hasVat": true}', "7") is None  # no rate
    assert vat_from_page_html('"product": {"id": 7, "hasVat": "no", "vatPercents": 22}', "7") is None
    assert vat_from_page_html("", "7") is None
    # two objects with different values: the offer's own one
    two = f'"product": {_obj(7, False, 22)}, "upsale": [{_obj(8, True, 20)}]'
    assert vat_from_page_html(two, "7") == (False, 22)
    assert vat_from_page_html(two, "8") == (True, 20)
    # the same id with two different values: cannot tell → None
    assert vat_from_page_html(f'"product": {_obj(7, False, 22)}, "upsale": [{_obj(7, True, 22)}]', "7") is None
    # no id given and no "product" key: cannot tell → None
    assert vat_from_page_html(f'"upsale": [{_obj(7, False, 22)}]') is None
    # by sku
    assert vat_from_page_html(f'"upsale": [{_obj(9, True, 10, "AB-1")}]', "AB-1") == (True, 10)


def test_reader_stores_vat_of_fetched_page(tmp_path):
    from app.pages.reader import ProductPages
    body = _page("kes_band").encode()
    pp = ProductPages(tmp_path / "p.sqlite", follow_family=False, min_interval_s=0,
                      transport=httpx.MockTransport(lambda r: httpx.Response(200, content=body)))
    assert pp.get(URL_4845) is not None
    assert VatCache(str(tmp_path / "p.sqlite")).get(URL_4845) == (False, 22)


# ------------------------------------------------------------------ lookup
def test_lookup_cache_hit_needs_no_fetch(tmp_path):
    cache = VatCache(str(tmp_path / "p.sqlite"))
    cache.put(URL_4845, (False, 22))
    def boom(req):
        raise AssertionError("no fetch on a cache hit")
    assert lookup_vat({"4845": URL_4845}, cache, transport=httpx.MockTransport(boom)) == {"4845": (False, 22)}


def test_lookup_fetches_once_and_caches(tmp_path):
    calls = []
    body = _page("ms_office_home").encode()
    def handler(req):
        calls.append(str(req.url))
        return httpx.Response(200, content=body)
    cache = VatCache(str(tmp_path / "p.sqlite"))
    for _ in range(2):  # budget 5 s: the process-wide 1 request per second slot may be taken by another test
        got = lookup_vat({"473568": URL_MS}, cache, budget_s=5, transport=httpx.MockTransport(handler))
        assert got == {"473568": (True, 22)}
    assert len(calls) == 1


def test_lookup_error_and_refused_url_are_unknown(tmp_path):
    cache = VatCache(str(tmp_path / "p.sqlite"))
    t = httpx.MockTransport(lambda r: httpx.Response(503))
    assert lookup_vat({"1": URL_MS, "2": "https://evil.example/x-2/", "3": None}, cache, transport=t) == \
        {"1": None, "2": None, "3": None}


# ------------------------------------------------------------------ КП
def _build(items, tmp_path, **kw):
    args = dict(client_name="ООО «Пример»", payment_terms=None, delivery_term=None, valid_until=None,
                out_dir=str(tmp_path), issue_date=date(2026, 11, 27), price_date=date(2026, 11, 25))
    args.update(kw)
    return build_kp(items, **args)


def test_kp_row_without_vat(tmp_path):
    res = _build([KPItem("KL4867RAKDS", "Kaspersky Endpoint Security", 50, D("3940.20"), card_vat=(False, 22))],
                 tmp_path)
    t = _text(res.path)
    assert "без НДС" in t
    assert "НДС уточнит менеджер" not in t
    assert "НДС по данным карточек товаров: не облагается." in t
    assert res.total == D("197010.00") and res.vat_total == D("0.00")
    assert len(PdfReader(res.path).pages) == 1


def test_kp_row_with_vat(tmp_path):
    res = _build([KPItem("EP2-06797", "Microsoft Office", 3, D("26939.47"), card_vat=(True, 22))], tmp_path)
    t = _text(res.path)
    # 3 × 26 939,47 = 80 818,41; VAT = 80 818,41 × 22 / 122 = 14 573,8116… → 14 573,81 (half-up)
    assert res.lines[0].vat_amount == D("14573.81") and res.vat_total == D("14573.81")
    assert "14 573,81" in t
    assert "НДС по данным карточек товаров: в том числе НДС 22 %: 14 573,81 руб." in t
    assert "НДС уточнит менеджер" not in t


def test_kp_unknown_row_keeps_todays_text(tmp_path):
    res = _build([KPItem("A1", "Товар", 1, D("5.00"), card_vat=(False, 22)), KPItem("A2", "Товар 2", 1, D("7.00"))],
                 tmp_path)
    t = _text(res.path)
    assert "Цены из каталога Store на 25.11.2026. НДС уточнит менеджер." in t
    assert "по данным карточек" not in t
    assert res.vat_total is None


def test_kp_coupon_drops_card_vat_amounts(tmp_path):
    res = _build([KPItem("A1", "Товар", 2, D("100.00"), card_vat=(True, 22))], tmp_path,
                 discount={"percent": 5, "code": None})
    t = _text(res.path)
    assert "НДС уточнит менеджер" in t and res.vat_total is None


class _Cat:
    def __init__(self, urls):
        self.urls = urls

    def get_offer(self, oid):
        return {"url": self.urls.get(oid)}


def _row(oid, price="3940.20", qty=50):
    return {"offer_id": oid, "article": "KL4867RAKDS", "name": "Kaspersky Endpoint Security", "quantity": qty,
            "price": D(price), "note": None}


def test_adapter_hanging_fetch_keeps_kp_fast(tmp_path, monkeypatch):
    monkeypatch.setenv("KP_VAT", "1")
    monkeypatch.setenv("PAGES_PATH", str(tmp_path / "p.sqlite"))
    monkeypatch.setattr(deps, "KP_DIR", str(tmp_path))
    release = threading.Event()

    def hang(req):
        release.wait(10)
        return httpx.Response(200, content=b"")

    import app.pages.vat as vat
    real = vat.lookup_vat
    monkeypatch.setattr(vat, "lookup_vat", lambda *a, **k: real(*a, transport=httpx.MockTransport(hang), **k))
    call = deps._kp_adapter(build_kp, _Cat({"4845": URL_4845}))
    t0 = time.monotonic()
    path = call([_row("4845")], "ООО «Пример»", None, None, None)
    took = time.monotonic() - t0
    release.set()
    assert took < 2.0, took
    t = _text(path)
    assert "НДС уточнит менеджер" in t and "без НДС" not in t


def test_adapter_cached_vat_is_fast(tmp_path, monkeypatch):
    monkeypatch.setenv("KP_VAT", "1")
    monkeypatch.setenv("PAGES_PATH", str(tmp_path / "p.sqlite"))
    monkeypatch.setattr(deps, "KP_DIR", str(tmp_path))
    VatCache(str(tmp_path / "p.sqlite")).put(URL_4845, (False, 22))
    call = deps._kp_adapter(build_kp, _Cat({"4845": URL_4845}))
    t0 = time.monotonic()
    path = call([_row("4845")], "ООО «Пример»", None, None, None)
    assert time.monotonic() - t0 < 1.0
    t = _text(path)
    assert "без НДС" in t and "НДС уточнит менеджер" not in t


def test_adapter_off_by_env(tmp_path, monkeypatch):
    monkeypatch.setenv("KP_VAT", "0")
    monkeypatch.setenv("PAGES_PATH", str(tmp_path / "p.sqlite"))
    monkeypatch.setattr(deps, "KP_DIR", str(tmp_path))
    VatCache(str(tmp_path / "p.sqlite")).put(URL_4845, (False, 22))
    path = deps._kp_adapter(build_kp, _Cat({"4845": URL_4845}))([_row("4845")], "ООО «Пример»", None, None, None)
    assert "НДС уточнит менеджер" in _text(path)
