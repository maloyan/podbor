"""Fix wave 4: the catalog reproductions of eval/TRIAGE.md and the shop owner's kick-off rules, on real feed offers.

Fast tests use tests/fixtures/feed_small.xml. Slow tests use the full catalog (CATALOG_TEST_DB or var/catalog.sqlite).
"""
import glob
import re
from collections import Counter
from decimal import Decimal
from pathlib import Path

import pytest

from tests.fixtures.catalog_fixtures import cat, full_cat, small_db  # noqa: F401

BOTH = ["cat", pytest.param("full_cat", marks=pytest.mark.slow)]
MDAEMON = "alt-n-technologies-ltd/mdaemon"
MDAEMON_MS = "alt-n-technologies-ltd/mdaemon-messaging-server"
CSP5 = "kripto-pro/csp-5.0"
KES_STD = "kaspersky/kaspersky-endpoint-security-для-бизнеса-стандартный"
KES_EXT = "kaspersky/kaspersky-endpoint-security-для-бизнеса-расширенный"
KES_CLOUD = "kaspersky/kaspersky-endpoint-security-cloud"
DRWEB_LBP = "drweb/антивирус-+-центр-управления"
DRWEB_LBS = "drweb/антивирус-+-центр-управления-lbs"
SHOP = "https://store.softline.ru"


# ---------- 1. a shop page URL resolves to the product line of that page ----------
@pytest.mark.parametrize("db", BOTH)
def test_mdaemon_page_url_is_the_mdaemon_family_not_security_gateway(request, db):
    c = request.getfixturevalue(db)
    h = c.lookup([f"{SHOP}/alt-n-technologies-ltd/alt-n-technologies-mdaemon-email-server/"])[0]
    assert h.status == "found" and h.kind == "slug" and h.method == "slug_words"
    assert [x.line_id for x in h.lines[:2]] in ([MDAEMON_MS, MDAEMON], [MDAEMON, MDAEMON_MS])
    assert all("security-gateway" not in x.line_id for x in h.lines)


@pytest.mark.parametrize("db", BOTH)
@pytest.mark.parametrize("url", [f"{SHOP}/kripto-pro/cryptopro-csp/", "store.softline.ru/kripto-pro/cryptopro-csp/",
                                 f"{SHOP}/kripto-pro/csp/?utm=1#license"])
def test_cryptopro_csp_page_url_is_csp_5(request, db, url):
    h = request.getfixturevalue(db).lookup([url])[0]
    assert h.lines and h.lines[0].line_id == CSP5


@pytest.mark.parametrize("db", BOTH)
def test_page_slug_number_is_a_version_not_an_offer_id(request, db):
    c = request.getfixturevalue(db)
    h = c.lookup([f"{SHOP}/basealt/alt-rabochaya-stantsiya-110/"])[0]  # «11.0» in the shop's slug
    assert h.lines and h.lines[0].line_id == "basealt/альт-рабочая-станция-11"


@pytest.mark.slow
@pytest.mark.parametrize("path,line_id", [
    ("kaspersky/kaspersky-endpoint-security-dlya-biznesa-rasshirennyiy/", KES_EXT),
    ("kaspersky/kaspersky-endpoint-security-dlya-biznesa-standartnyiy/", KES_STD),
    ("microsoft/microsoft-windows-professional-11/", "microsoft/microsoft-windows-11-pro-fqc-10572"),
    ("microsoft/microsoft-365-for-family/", "microsoft/microsoft-365-для-семьи"),
    ("basealt/alt-server-10/", "basealt/альт-сервер-11"),
    ("alteks-soft/redcheck/", "alteks-soft/redcheck"),
    ("navicat/navicat-for-mysql/", "navicat/for-mysql"),
    ("astralinux/rubackup-oneclick/", "astralinux/программный-комплекс-rubackup-oneclick"),
    ("kripto-pro/kriptoarm-gost/", "digt/криптоарм-гост"),  # a page of the Digt product under the КриптоПро slug
])
def test_page_urls_of_real_requests(full_cat, path, line_id):
    h = full_cat.lookup([f"{SHOP}/{path}"])[0]
    assert h.lines and h.lines[0].line_id == line_id, [x.line_id for x in h.lines]


@pytest.mark.parametrize("db", BOTH)
def test_offer_id_gone_from_the_feed_resolves_by_the_article_in_the_slug(request, db):
    # 496138 is not in the feed of 2026-11-25; its article LBS-AC-12M-1-B3 is
    h = request.getfixturevalue(db).lookup([f"{SHOP}/drweb/lbs-ac-12m-1-b3-496138/"])[0]
    assert h.method == "article_in_slug" and h.offers
    assert {o.vendor_code for o in h.offers} == {"LBS-AC-12M-1-B3"}


@pytest.mark.slow
def test_hardware_code_slug_is_not_matched_to_unrelated_goods(full_cat):
    for path in ("dell/470-acfc-181720/", "super-flower/sf-2000f14hp-194493/", "wondershare/wondershare-repairit/"):
        h = full_cat.lookup([f"{SHOP}/{path}"])[0]
        assert h.status == "not_found", (path, [x.line_id for x in h.lines])


# ---------- 2. КриптоПро: one line per version, search, picks ----------
def test_csp_5_offers_are_one_line(cat):
    ids = {"410137": ("new", 0, "Рабочая станция"), "411620": ("new", 12, "Рабочая станция"),
           "197958": ("new", 0, "Сервер"), "197894": ("upgrade", 0, "Рабочая станция"),
           "197895": ("upgrade", 0, "Сервер"), "509628": ("support", 24, None)}
    for oid, (kind, term, purpose) in ids.items():
        o = cat.get_offer(oid)
        assert o.line_id == CSP5, oid
        assert (o.license_kind, o.term_months, o.purpose) == (kind, term, purpose), oid
    assert cat.get_line(CSP5).title == "КриптоПро CSP 5.0"
    assert cat.get_offer("487264").line_id != CSP5  # an OCSP Server certificate of «ПАК Службы УЦ 2.0», not CSP 5.0


@pytest.mark.parametrize("db", BOTH)
@pytest.mark.parametrize("query", ["криптопро csp", "крипто про 5", "csp 5.0 бессрочная на одно рабочее место",
                                   "КриптоПро CSP 5.0", "kriptopro csp 5.0 bessrochnaya",
                                   "криптопро csp бессрочная лицензия скзи криптопро csp 5.0", "cryptopro csp"])
def test_csp_search_reaches_csp_5_in_top_3(request, db, query):
    hits = request.getfixturevalue(db).search_lines(query, limit=8)
    assert CSP5 in [h.line_id for h in hits[:3]], [h.line_id for h in hits]


@pytest.mark.slow
def test_csp_search_puts_csp_5_first(full_cat):
    assert full_cat.search_lines("криптопро csp", limit=3)[0].line_id == CSP5
    assert full_cat.search_lines("csp 5.0 бессрочная на одно рабочее место", limit=3)[0].line_id == CSP5


@pytest.mark.parametrize("db", BOTH)
@pytest.mark.parametrize("q,slots,offer,total", [
    (1, {"term_months": 0, "purpose": "Рабочая станция"}, "410137", "3700.00"),
    (10, {"term_months": 0, "purpose": "Рабочая станция"}, "410137", "37000.00"),
    (1, {"term_months": 12}, "411620", "1850.00"),
    (10, {"term_months": 12}, "411620", "18500.00"),
    (1, {"purpose": "Сервер"}, "197958", "70000.00"),
    (1, {"license_kind": "support"}, "509628", "813337.00"),
    (1, {"license_kind": "upgrade", "purpose": "Рабочая станция"}, "197894", "1850.00"),
])
def test_csp_5_picks(request, db, q, slots, offer, total):
    r = request.getfixturevalue(db).pick_offer(CSP5, quantity=q, **slots)
    assert r.status == "exact" and r.offer.id == offer and r.total == Decimal(total)
    assert r.in_stock is True


@pytest.mark.parametrize("db", BOTH)
def test_csp_5_with_no_term_asks_the_term(request, db):
    c = request.getfixturevalue(db)
    r = c.pick_offer(CSP5, quantity=1)
    assert r.status == "ambiguous" and r.split_slot == "term_months"
    assert set(r.split_values) == {"бессрочная", "1 год"} and {"410137", "411620"} <= {x.offer.id for x in r.candidates}
    r = c.pick_offer(CSP5, quantity=1, term_months=0)
    assert r.status == "ambiguous" and r.split_slot == "purpose"  # workstation or server: one question
    assert r.covers is None and all(x.covers == 1 for x in r.candidates if x.offer.purpose == "Рабочая станция")


@pytest.mark.parametrize("db", BOTH)
def test_kriptoarm_is_found(request, db):
    hits = request.getfixturevalue(db).search_lines("криптоарм", limit=3)
    assert hits and "КриптоАРМ" in hits[0].title and hits[0].vendor == "Digt"


# ---------- 3. quantity above the largest band ----------
@pytest.mark.parametrize("db", BOTH)
def test_quantity_above_largest_band_is_out_of_band_with_no_other_product(request, db):
    c = request.getfixturevalue(db)
    r = c.pick_offer(KES_STD, quantity=700, license_kind="new", term_months=12)
    assert r.status == "quantity_out_of_band"
    assert r.nearest["max_quantity"] == [499] and "lines" not in r.nearest and "line_ids" not in r.nearest
    assert r.candidates == [] and r.offer is None
    assert "менеджер" in r.explain
    # below the smallest band the vendor's fitting lines are still named (wave 3)
    r5 = c.pick_offer(KES_STD, quantity=5, term_months=12)
    assert r5.status == "quantity_out_of_band" and r5.nearest["min_quantity"] == [10]


# ---------- 4. KES Cloud: the client's words select the edition ----------
@pytest.mark.parametrize("db", BOTH)
@pytest.mark.parametrize("edition,line_id", [(None, KES_CLOUD), ("Cloud", KES_CLOUD),
                                             ("Plus", KES_CLOUD + "-plus"), ("Cloud Plus", KES_CLOUD + "-plus"),
                                             ("плюс", KES_CLOUD + "-plus"),
                                             ("Pro", KES_CLOUD + "-professional"),
                                             ("Cloud Pro", KES_CLOUD + "-professional"),
                                             ("Professional", KES_CLOUD + "-professional")])
def test_kes_cloud_edition_from_client_words(request, db, edition, line_id):
    slots = {"edition": edition} if edition else {}
    r = request.getfixturevalue(db).pick_offer(KES_CLOUD, quantity=5, term_months=12, license_kind="new",
                                               org_type="commercial", **slots)
    assert r.status == "exact", (r.status, r.split_slot, r.split_values)
    assert r.offer.line_id == line_id
    if edition in (None, "Cloud"):
        assert r.offer.id == "340507"


# ---------- 5. English Kaspersky editions ----------
@pytest.mark.slow
@pytest.mark.parametrize("query,line_id", [("Kaspersky Endpoint Security for Business Select", KES_STD),
                                           ("KES for Business Select", KES_STD),
                                           ("Kaspersky Endpoint Security for Business Advanced", KES_EXT)])
def test_english_edition_names_rank_the_line(full_cat, query, line_id):
    hits = full_cat.search_lines(query, limit=5)
    assert line_id in [h.line_id for h in hits[:2]], [h.line_id for h in hits]
    if "Select" in query:
        assert hits[0].line_id == KES_STD


@pytest.mark.parametrize("db", BOTH)
@pytest.mark.parametrize("edition,line_id", [("Select", KES_STD), ("Стандартный", KES_STD),
                                             ("Advanced", KES_EXT), ("Расширенный", KES_EXT)])
def test_english_edition_in_the_edition_slot(request, db, edition, line_id):
    r = request.getfixturevalue(db).pick_offer(KES_STD, quantity=30, license_kind="new", term_months=12,
                                               org_type="commercial", edition=edition)
    assert r.status == "exact" and r.offer.line_id == line_id


@pytest.mark.parametrize("db", BOTH)
def test_select_for_30_is_the_juror_card(request, db):
    r = request.getfixturevalue(db).pick_offer(KES_STD, quantity=30, license_kind="new", term_months=12,
                                               org_type="commercial", edition="Select")
    assert r.offer.id == "4985" and r.unit_price == Decimal("2813.40") and r.total == Decimal("84402.00")


# ---------- 6. Dr.Web: LBS and LBP articles are different products ----------
def test_drweb_series_split(cat):
    lbp = cat._offers_of(DRWEB_LBP)
    lbs = cat._offers_of(DRWEB_LBS)
    assert lbp and lbs
    assert {o.vendor_code[:3] for o in lbp if o.vendor_code} == {"LBP"}
    assert {o.vendor_code[:3] for o in lbs if o.vendor_code} == {"LBS"}
    assert "LBS" in cat.get_line(DRWEB_LBS).title
    assert cat.get_line(DRWEB_LBS).family_id != cat.get_line(DRWEB_LBP).family_id


@pytest.mark.parametrize("db", BOTH)
def test_drweb_lbs_two_year_twin_never_crosses_to_lbp(request, db):
    c = request.getfixturevalue(db)
    lk = c.lookup(["LBS-AC-12M-25-A3"])[0]
    line = next(o.line_id for o in lk.offers if o.id == "496056")
    assert line == DRWEB_LBS
    r = c.pick_offer(line, quantity=25, term_months=24, license_kind="new")
    assert r.status == "exact" and r.offer.id == "496071" and r.total == Decimal("264705.88")
    r = c.pick_offer(line, quantity=25, license_kind="new")
    for x in [r, *r.candidates]:
        if x.offer is not None:
            assert x.offer.vendor_code.startswith("LBS")
    r = c.pick_offer(DRWEB_LBP, quantity=25, term_months=24, license_kind="new", org_type="commercial")
    assert r.status == "exact" and r.offer.vendor_code.startswith("LBP")


# ---------- 7. stock = price presence ----------
def test_in_stock_is_price_presence(cat):
    o = cat.get_offer("436608")  # priced, the feed says available="false"
    assert o.price is not None and o.feed_available is False and o.available is False and o.in_stock is True
    d = o.model_dump(mode="json")
    assert d["in_stock"] is True and d["feed_available"] is False
    unpriced = cat._offers_where("price IS NULL", limit=1)[0]
    assert unpriced.in_stock is False
    r = cat.price_offer("436608", 1)
    assert r.status == "exact" and r.in_stock is True
    h = cat.get_line(o.line_id)
    assert h.in_stock is True and h.model_dump()["in_stock"] is True


def test_rank_ignores_the_feed_available_flag(cat):
    from app.catalog.variants import _rank

    o = cat.get_offer("436608")
    assert _rank(o) == _rank(o.model_copy(update={"available": True}))


@pytest.mark.slow
def test_priced_offers_with_available_false_count(full_cat):
    n = full_cat._con().execute("SELECT count(*) FROM offers WHERE price IS NOT NULL AND available=0").fetchone()[0]
    assert n == 11170  # these change status: «под заказ» -> in stock
    assert full_cat._con().execute("SELECT count(*) FROM offers WHERE price IS NULL AND available=1").fetchone()[0] == 0


# ---------- 8. close products ----------
@pytest.mark.parametrize("db", BOTH)
def test_similar_mdaemon_standard_is_messaging_server_first(request, db):
    res = request.getfixturevalue(db).similar("MDaemon Standard")
    assert res[0].line_id == MDAEMON_MS and res[0].why == "та же линейка, другая редакция"
    assert MDAEMON in [h.line_id for h in res[:2]]
    assert all(h.why and h.in_stock is (h.n_priced > 0) for h in res)


@pytest.mark.slow
def test_similar_kaspersky_total_fortress_is_real_kaspersky_business_lines(full_cat):
    res = full_cat.similar("Kaspersky Total Fortress")
    assert len(res) >= 3
    assert all("Касперск" in h.vendor or "Kaspersky" in h.vendor for h in res)
    assert all("fortress" not in h.title.lower() for h in res)
    assert res[0].line_id == "kaspersky/kaspersky-total-security-для-бизнеса" and res[0].in_stock
    assert all(h.in_stock for h in res)


@pytest.mark.parametrize("db", BOTH)
def test_similar_photoshop_elements_2030_is_real_photoshop_lines(request, db):
    res = request.getfixturevalue(db).similar("Photoshop Elements 2030")
    adobe = [h.vendor.startswith("Adobe") and "photoshop" in h.title.lower() for h in res]
    assert res and adobe[0] and adobe == sorted(adobe, reverse=True)  # the Adobe Photoshop lines come first
    if db == "full_cat":
        assert all(adobe[:3])
    assert all("2030" not in h.title for h in res)
    assert all(h.in_stock is (h.n_priced > 0) for h in res)  # the price status is told, priced or not


@pytest.mark.parametrize("db", BOTH)
def test_similar_of_a_line_id(request, db):
    res = request.getfixturevalue(db).similar(KES_CLOUD, limit=5)
    ids = [h.line_id for h in res]
    assert KES_CLOUD not in ids
    assert set(ids[:2]) == {KES_CLOUD + "-plus", KES_CLOUD + "-professional"}
    assert all(h.why == "та же линейка, другая редакция" for h in res[:2])
    assert {h.why for h in res} <= {"та же линейка, другая редакция", "тот же вендор, тот же класс",
                                    "другой вендор, тот же класс"}


@pytest.mark.slow
def test_similar_other_version(full_cat):
    res = full_cat.similar("КриптоПро CSP 7.0")
    assert res[0].line_id == CSP5


# ---------- 9. search with a quantity prices the cheapest exact candidate ----------
@pytest.mark.slow
def test_small_office_line_gets_a_price_for_5(full_cat):
    hits = full_cat.search_lines("касперский", quantity=5, limit=30)
    by = {h.line_id: h for h in hits}
    ksos = by["kaspersky/kaspersky-small-office-security"]
    assert ksos.fits_quantity and ksos.offer_for_quantity is not None and ksos.price_for_quantity is not None
    top = [h.line_id for h in hits[:3]]
    assert "kaspersky/kaspersky-security-для-виртуальных-и-облачных-сред" not in top


# ---------- 10. sweep of the real requests' page URLs (regression net) ----------
CHATS = Path(__file__).parent.parent / "data" / "chats"


def _page_urls(c) -> list[str]:
    """Product page URLs of the real requests: /<vendor slug>/<page>/ of store.softline.ru (not a category, search or
    the basket). Only the URL field is read; the client text is not copied anywhere."""
    vs = {r[0] for r in c._con().execute("SELECT DISTINCT vendor_slug FROM lines WHERE vendor_slug<>''")}
    out = []
    for f in sorted(glob.glob(str(CHATS / "*.txt"))):
        for line in open(f, encoding="utf-8"):
            m = re.match(r"^#\d+ \[[^\]]*\] \[([^\]]*)\]", line)
            if not m:
                continue
            p = re.sub(r"^https?://", "", re.sub(r"[?#].*", "", m.group(1)))
            segs = [s for s in p.split("/")[1:] if s]
            if p.startswith("store.softline.ru/") and len(segs) >= 2 and segs[0] in vs:
                out.append("https://" + p)
    return out


@pytest.mark.slow
def test_real_request_page_urls_resolve(full_cat):
    urls = _page_urls(full_cat)
    if not urls:
        pytest.skip("data/chats is not here")
    by = Counter()
    for u in urls:
        h = full_cat.lookup([u])[0]
        by[h.method if h.status == "found" and (h.offers or h.lines) else "unresolved"] += 1
    resolved = sum(v for k, v in by.items() if k != "unresolved")
    assert resolved / len(urls) >= 0.85, by
    assert by["offer_id_in_url"] >= 60 and by["slug_words"] >= 150, by
