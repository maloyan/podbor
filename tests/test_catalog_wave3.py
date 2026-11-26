"""Fix wave 3: defects found by the shop owner (juror) and the agent module, on real feed offers.

Fast tests use tests/fixtures/feed_small.xml. Slow tests use the full catalog (CATALOG_TEST_DB or var/catalog.sqlite).
"""
import random
from decimal import Decimal

import pytest

from tests.fixtures.catalog_fixtures import cat, full_cat, small_db  # noqa: F401

MDAEMON = "alt-n-technologies-ltd/mdaemon"
MDAEMON_MS = "alt-n-technologies-ltd/mdaemon-messaging-server"
KSOS = "kaspersky/kaspersky-small-office-security"
KES_STD = "kaspersky/kaspersky-endpoint-security-для-бизнеса-стандартный"
KS_MAIL = "kaspersky/kaspersky-security-для-почтовых-серверов"
MAIL_FILES = "не знаю, что нужно, но хотим защитить почту и файлы на 50 сотрудников"


# ---------- 1. family-wide split ----------
@pytest.mark.parametrize("db", ["cat", pytest.param("full_cat", marks=pytest.mark.slow)])
def test_mdaemon_term_split_covers_the_whole_family(request, db):
    c = request.getfixturevalue(db)
    r = c.pick_offer(MDAEMON, quantity=20, license_kind="new")
    assert r.status == "ambiguous" and r.split_slot == "term_months"
    assert r.split_values == ["1 год", "2 года", "3 года"]
    assert "19576" in {x.offer.id for x in r.candidates}  # the 12-month offer lives in «MDaemon Messaging Server»
    r12 = c.pick_offer(MDAEMON, quantity=20, license_kind="new", term_months=12)
    assert r12.status == "exact" and r12.offer.id == "19576" and r12.line_id == MDAEMON_MS


@pytest.mark.slow
def test_family_pool_keeps_other_products_apart(full_cat):
    # «Kaspersky Security для почтовых серверов» and «… для интернет-шлюзов» share a family id, not a product.
    m = full_cat.line_variants(KS_MAIL, license_kind="new", term_months=12)
    assert m.lines_used == [KS_MAIL]
    # KES Стандартный stays Стандартный unless the client names another edition
    r = full_cat.pick_offer(KES_STD, quantity=50, license_kind="new", term_months=12)
    assert r.status == "exact" and r.offer.line_id == KES_STD
    r = full_cat.pick_offer(KES_STD, quantity=50, license_kind="new", term_months=12, edition="Расширенный")
    assert r.status == "exact" and r.offer.line_id == "kaspersky/kaspersky-endpoint-security-для-бизнеса-расширенный"


# ---------- 2. need_variants quality ----------
@pytest.mark.slow
def test_mail_and_files_for_50_seats(full_cat):
    res = full_cat.need_variants([650, 3656], 50, text=MAIL_FILES)
    assert len(res) == 2 and all(r.status == "exact" for r in res)
    assert len({r.offer.vendor for r in res}) == 2
    for r in res:
        assert r.covers is not None and r.covers >= 50 and r.total == r.unit_price * r.quantity
        assert r.offer.license_kind == "new"
        assert "систем хранения" not in r.offer.name and "серверов" not in r.offer.display_name.split("Количество")[-1]
        assert r.total < Decimal("487940")  # the storage-server licence of the juror's report


@pytest.mark.slow
def test_mail_and_files_with_exchange_hint(full_cat):
    res = full_cat.need_variants([650, 3656], 50, text=MAIL_FILES, hints=["Exchange"])
    assert len(res) == 2 and len({r.offer.vendor for r in res}) == 2
    # Wave 6: the feed sells KS_MAIL only for Linux/FreeBSD («Платформа:» of all 80 offers), so an Exchange shop
    # never gets it; the text names mail AND files, so both variants are Windows suites that cover both.
    assert all(r.offer.line_id != KS_MAIL for r in res)
    assert all("Windows" in r.offer.platforms or r.offer.platform_unknown for r in res)


@pytest.mark.slow
def test_office_suite_for_20_users_is_what_the_feed_prices(full_cat):
    res = full_cat.need_variants([1145, 222323, 870], 20, text="офисный пакет на 20 пользователей")
    assert len(res) == 2 and all(r.status == "exact" for r in res)
    assert all(r.covers == 20 and r.offer.price is not None for r in res)
    # МойОфис and Р7 have no price in the feed: they are not offered as priced variants
    assert not any("МойОфис" in r.offer.name or "Р7" in r.offer.name for r in res)


@pytest.mark.slow
def test_nothing_priced_says_so(full_cat):
    res = full_cat.need_variants([222323], 20, text="российский офис на 20 пользователей",
                                 hints=["МойОфис"], license_kind="renewal", term_months=99)
    assert res and all(r.status == "no_price" and "цены в фиде нет" in r.explain for r in res)


@pytest.mark.slow
def test_small_office_antivirus_5_pcs_gets_small_packs(full_cat):
    res = full_cat.need_variants([650, 687], 5, text="антивирус на 5 ПК для небольшого офиса")
    assert len(res) == 2 and len({r.offer.vendor for r in res}) == 2
    assert all(r.status == "exact" and r.covers == 5 for r in res)
    assert KSOS in {r.offer.line_id for r in res}


@pytest.mark.slow
def test_preferred_lines_exist_priced_and_available(full_cat):
    from app.catalog.needs import load_needs

    needs = load_needs()
    filled = [n for n in needs if n.get("preferred_lines")]
    assert len(filled) >= 12
    for n in filled:
        for lid in n["preferred_lines"]:
            h = full_cat.get_line(lid)
            assert h and h.n_priced > 0 and h.n_available > 0, (n["id"], lid)


# ---------- 3. small quantities below the minimum band ----------
def test_juror_articles_for_ksos(cat):
    arts = {o.vendor_code: o for h in cat.lookup(["KL4546RAEFS", "KL4546RAEDS", "KL4141RCEFS"]) for o in h.offers}
    assert (arts["KL4546RAEFS"].price, arts["KL4546RAEFS"].band_from, arts["KL4546RAEFS"].band_to) == (Decimal("2242.80"), 5, 9)
    assert (arts["KL4546RAEDS"].price, arts["KL4546RAEDS"].term_months) == (Decimal("3588.30"), 24)
    assert (arts["KL4141RCEFS"].price, arts["KL4141RCEFS"].price_unit, arts["KL4141RCEFS"].pack_size) == (Decimal("6739.20"), "per_pack", 5)
    assert {o.line_id for o in arts.values()} == {KSOS}


@pytest.mark.slow
def test_kes_for_5_pcs_names_the_lines_that_fit(full_cat):
    r = full_cat.pick_offer(KES_STD, quantity=5, term_months=12)
    assert r.status == "quantity_out_of_band"
    assert r.nearest["min_quantity"] == [10]
    assert r.nearest["line_ids"][0] == KSOS
    assert r.candidates[0].offer.vendor_code == "KL4141RCEFS" and r.candidates[0].total == Decimal("6739.20")
    assert any(c.offer.line_id == KES_STD and c.quantity == 10 for c in r.candidates)  # the minimum stays visible
    m = full_cat.family_variants(KES_STD, quantity=5)
    assert m.nearest["line_ids"][0] == KSOS


@pytest.mark.slow
@pytest.mark.parametrize("query,fit_line,unfit_line", [
    ("касперский", KSOS, KES_STD),
    ("доктор веб", "drweb/комплексная-защита", None),
])
def test_search_with_quantity_5(full_cat, query, fit_line, unfit_line):
    hits = full_cat.search_lines(query, quantity=5, limit=30)
    by = {h.line_id: h for h in hits}
    assert by[fit_line].fits_quantity is True
    if unfit_line:
        assert by[unfit_line].fits_quantity is False
        assert hits.index(by[fit_line]) < hits.index(by[unfit_line])
    first_unfit = next((i for i, h in enumerate(hits) if not h.fits_quantity), len(hits))
    assert all(h.fits_quantity for h in hits[:first_unfit])


@pytest.mark.slow
def test_search_kes_for_50_prices_the_default(full_cat):
    hits = full_cat.search_lines("kaspersky endpoint security", quantity=50, limit=8)
    kes = next(h for h in hits if h.line_id == KES_STD)
    assert kes.fits_quantity and kes.price_for_quantity == Decimal("135765.00") and kes.offer_for_quantity == "4986"


# ---------- 4. two terms in one request ----------
@pytest.mark.parametrize("term,article,total", [(12, "KL4546RAEFS", "11214.00"), (24, "KL4546RAEDS", "17941.50")])
def test_ksos_5_pcs_one_and_two_years(cat, term, article, total):
    r = cat.pick_offer(KSOS, quantity=5, term_months=term)
    pick = r if r.status == "exact" else next(c for c in r.candidates if c.offer.vendor_code == article)
    assert pick.offer.vendor_code == article and pick.total == Decimal(total)
    assert pick.offer.term_months == term and pick.offer.license_kind == "new"


# ---------- 5. search ranking ----------
@pytest.mark.slow
def test_microsoft_office_outranks_a_security_product_for_office_365(full_cat):
    hits = full_cat.search_lines("майкрософт офис", limit=5)
    assert hits[0].title.startswith("Microsoft Office")
    assert all(h.n_priced is not None and h.n_available is not None for h in hits)


@pytest.mark.slow
def test_autocad_line_first_even_with_no_price(full_cat):
    hits = full_cat.search_lines("автокад", limit=8)
    assert hits[0].vendor == "Autodesk" and hits[0].title.startswith("AutoCAD")
    assert hits[0].n_priced == 0 and hits[0].n_available == 0
    assert any(h.vendor != "Autodesk" and h.n_priced > 0 for h in hits)  # third-party add-ons follow


# ---------- 6. КОМПАС-Строитель v23 ----------
@pytest.mark.slow
def test_kompas_stroitel_v23_is_a_crossgrade(full_cat):
    hits = full_cat.search_lines("компас-строитель v23", limit=3)
    h = next(h for h in hits if h.line_id == "ascon/компас-график-v25")
    assert {"534943", "534944"} <= set(h.matched_offer_ids) and h.matched_license_kinds == ["crossgrade"]
    lk = full_cat.lookup(["компас-строитель v23"])[0]
    assert lk.kind == "offer_name" and {"534943", "534944"} <= {o.id for o in lk.offers[:3]}
    assert all(o.license_kind == "crossgrade" for o in lk.offers)


def test_kompas_lookup_on_fixture(cat):
    lk = cat.lookup(["компас-строитель v23"])[0]
    assert {"534943", "534944"} <= {o.id for o in lk.offers} and lk.offers[0].license_kind == "crossgrade"


# ---------- 7. Astra Linux SE 1.8 Орёл, 3 workstations ----------
@pytest.mark.slow
def test_astra_orel_default_is_a_new_licence_not_support(full_cat):
    line = full_cat.get_offer("489919").line_id
    assert full_cat.get_offer("517991").license_kind == "support"  # «тип Базовая, на 12 мес. (для МСП)»: support only
    r = full_cat.pick_offer(line, quantity=3, edition="Орёл", purpose="Рабочая станция")
    assert r.status == "ambiguous" and r.defaults_applied.get("license_kind") == "new"
    assert "бессрочная" in r.split_values and "support_level" in r.nearest
    assert all(c.offer.license_kind == "new" and c.offer.id != "517991" for c in r.candidates)
    r0 = full_cat.pick_offer(line, quantity=3, edition="Орёл", purpose="Рабочая станция", term_months=0)
    assert r0.status == "ambiguous" and r0.split_slot == "support_level"
    r1 = full_cat.pick_offer(line, quantity=3, edition="Орёл", purpose="Рабочая станция", term_months=0,
                             support_level="Стандартная", support_months=12)
    assert r1.status == "exact" and r1.offer.id == "489919" and r1.total == Decimal("36000.00") and r1.covers == 3
    r2 = full_cat.pick_offer(line, quantity=3, edition="Орёл", purpose="Рабочая станция", term_months=0,
                             support_level="Привилегированная", support_months=12)
    assert r2.offer.id == "489916" and r2.total == Decimal("61200.00")
    a = full_cat.auto_pick(line, 3, edition="Орёл", purpose="Рабочая станция")
    assert a.offer.license_kind == "new"
    sup = full_cat.pick_offer(line, quantity=3, edition="Орёл", purpose="Рабочая станция", license_kind="support",
                              support_level="Базовая", support_months=12)
    assert sup.status == "exact" and sup.offer.id == "517991"  # only when asked


# ---------- 8. sanity sweep ----------
def _sweep_errors(c, lid, q, r):
    from app.catalog.variants import NOT_DEFAULT_KINDS, NOT_DEFAULT_ORGS, seats_per_unit

    offers = c._offers_of(lid)
    only_kind = all(o.license_kind in NOT_DEFAULT_KINDS for o in offers)
    only_org = all(o.org_type in NOT_DEFAULT_ORGS for o in offers)
    errs = []
    for x in [r, *(r.candidates if r.status == "ambiguous" else [])]:
        if x.status != "exact":
            continue
        o = x.offer
        if o.price is None or x.unit_price != o.price:
            errs.append("price")
        if x.total != (x.unit_price * x.quantity).quantize(Decimal("0.01")):
            errs.append("total")
        if o.price_unit == "per_pack" and x.covers is not None and x.covers != x.quantity * (seats_per_unit(o) or 1):
            errs.append("packs")
        if q and x.covers is not None and x.covers < q:
            errs.append("covers")
        if o.license_kind in NOT_DEFAULT_KINDS and not only_kind:
            errs.append(f"kind {o.license_kind}")
        if o.org_type in NOT_DEFAULT_ORGS - {"home"} and not only_org:
            errs.append(f"org {o.org_type}")
    return errs


@pytest.mark.slow
def test_sanity_sweep_40_lines(full_cat):
    ids = [r[0] for r in full_cat._con().execute("SELECT line_id FROM lines WHERE n_priced>=20 ORDER BY line_id")]
    random.Random(3).shuffle(ids)
    bad = []
    for lid in ids[:40]:
        for q in (1, 10, 50):
            r = full_cat.pick_offer(lid, quantity=q)
            if e := _sweep_errors(full_cat, lid, q, r):
                bad.append((lid, q, e))
        r = full_cat.auto_pick(lid, None)
        if e := _sweep_errors(full_cat, lid, None, r):
            bad.append((lid, None, e))
    assert not bad, bad
