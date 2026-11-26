"""Catalog behaviour on the fixture feed (real offers, no network, no model)."""
from decimal import Decimal

import pytest

from tests.fixtures.catalog_fixtures import cat, full_cat, small_db  # noqa: F401

KES_STD = "kaspersky/kaspersky-endpoint-security-для-бизнеса-стандартный"


def _line(cat, query, vendor_part=""):
    hits = cat.search_lines(query, limit=5)
    assert hits, query
    return hits[0]


# 1. Repeated params, band, per_unit price and total
def test_repeated_params_kept_as_lists(cat):
    o = cat.get_offer("4986")
    assert o.params["К-во узлов"][:3] == ["50", "51", "52"]
    assert (o.band_from, o.band_to) == (50, 99)


def test_kes_identical_names_split_by_band(cat):
    m = cat.line_variants(KES_STD, license_kind="new", term_months=12, org_type="commercial")
    bands = m.dimensions["band"]
    assert len(bands) >= 6
    names = {o.name for o in cat._offers_of(KES_STD) if o.license_kind == "new" and o.term_months == 12 and o.org_type == "commercial"}
    assert len(names) <= 2  # same name, different bands


def test_pick_kes_50_nodes(cat):
    r = cat.pick_offer(KES_STD, quantity=50, license_kind="new", term_months=12, org_type="commercial")
    assert r.status == "exact", r.explain
    assert r.offer.id == "4986"
    assert r.offer.band_from <= 50 <= r.offer.band_to
    assert r.offer.price_unit == "per_unit"
    assert r.unit_price == Decimal("2715.30")
    assert r.total == Decimal("2715.30") * 50
    assert isinstance(r.total, Decimal)


def test_pick_prefers_priced_offer_over_zero_twin(cat):
    r = cat.pick_offer(KES_STD, quantity=120, license_kind="new", term_months=12, org_type="commercial")
    assert r.status == "exact" and r.offer.id == "413711"


def test_pick_without_quantity_asks_band(cat):
    r = cat.pick_offer(KES_STD, license_kind="new", term_months=12, org_type="commercial")
    assert r.status == "ambiguous" and "band" in r.open_slots


# 2. MDaemon Standard -> no_match with nearest; between bands -> next band up
def test_mdaemon_standard_no_match(cat):
    line = _line(cat, "MDaemon")
    assert "mdaemon" in line.line_id
    r = cat.pick_offer(line.line_id, edition="Standard")
    assert r.status == "no_match"
    lines = r.nearest["lines"]
    assert any("MDaemon Messaging Server" in t for t in lines)
    assert "edition" in r.nearest
    assert "Standard" in r.explain


def test_pack_between_bands_goes_up(cat):
    # wave 3: the family split also holds the 24/36-month offers of «MDaemon», so the term is given here
    r = cat.pick_offer("alt-n-technologies-ltd/mdaemon-messaging-server", quantity=45, license_kind="new",
                       term_months=12)
    assert r.status == "exact", r.explain
    assert r.offer.band_to == 50 and r.offer.price_unit == "per_pack"
    assert r.total == r.offer.price and r.quantity == 1
    assert "50" in r.explain


def test_per_unit_below_min_band_goes_up(cat):
    # wave 3: a quantity below the minimum band is not sold silently at the minimum; the minimum stays a candidate
    r = cat.pick_offer(KES_STD, quantity=3, license_kind="new", term_months=12, org_type="commercial")
    assert r.status == "quantity_out_of_band"
    raised = [c for c in r.candidates if c.offer.line_id == KES_STD]
    assert raised and raised[0].quantity == raised[0].offer.band_from > 3
    assert "миним" in r.explain.lower()


# 4. line_variants open slots
def test_open_slots_order_and_only_splitting(cat):
    m = cat.line_variants(KES_STD)
    order = ["edition", "license_kind", "band", "term_months", "org_type"]
    assert m.open_slots == [s for s in order if s in m.open_slots]
    assert "license_kind" in m.open_slots and "band" in m.open_slots
    assert "edition" not in m.open_slots  # one edition in this line
    m2 = cat.line_variants(KES_STD, license_kind="new", term_months=12, org_type="commercial", quantity=50)
    assert m2.open_slots == []
    assert m2.n_offers >= 1


# 5. lookup
def test_lookup_kinds(cat):
    codes = ["KL4863RAQFS", "kl4863raq", "kl4863ra*fs", "4986", "https://store.softline.ru/kaspersky/kl4863laqfs-4986/",
             "/basealt/alt11-0100w1/", "MDaemon Messaging Server", "ID Store 19574", "LBW-BK-12M-10-A3",
             "nothing-like-this-zz", "kl4863raqfs", "/redsoft/red-os/"]
    hits = cat.lookup(codes)
    assert [h.code for h in hits] == codes
    assert hits[0].kind == "article" and hits[0].offers[0].id == "4986"
    assert hits[1].kind == "prefix" and hits[1].n_matched >= 1
    assert hits[2].kind == "wildcard" and hits[2].n_matched >= 5
    assert hits[3].kind == "offer_id" and hits[3].offers[0].id == "4986"
    assert hits[4].kind == "url" and hits[4].offers[0].id == "4986"
    assert hits[5].status == "found" and hits[5].offers[0].vendor == "BaseALT"
    assert hits[6].kind == "name" and "mdaemon" in hits[6].lines[0].line_id
    assert hits[7].offers[0].id == "19574"
    assert hits[9].status == "not_found"
    assert hits[11].status == "found" and hits[11].lines[0].vendor == "РЕД СОФТ"


@pytest.mark.slow
def test_lookup_wildcard_kl4500(full_cat):
    h = full_cat.lookup(["kl4500ra*fs"])[0]
    assert h.status == "found" and h.kind == "wildcard"
    assert all(o.vendor_code.lower().startswith("kl4500ra") for o in h.offers)


# 8. analogs
def test_analogs_for_mdaemon_are_russian_mail_servers(cat):
    hits = cat.analogs("alt-n-technologies-ltd/mdaemon-messaging-server", russian_only=True)
    assert hits
    assert all(h.is_russian and h.russian_source for h in hits)
    assert any("communigate" in h.title.lower() for h in hits)


def test_kaspersky_line_is_russian(cat):
    line = cat.search_lines("kaspersky endpoint security стандартный", limit=1)[0]
    assert line.is_russian and line.russian_source


# 9. display names, article fallback, price None
def test_cut_name_display(cat):
    import sqlite3

    con = sqlite3.connect(cat.path)
    ids = [r[0] for r in con.execute("SELECT id FROM offers WHERE name LIKE '%,' LIMIT 20")]
    assert len(ids) >= 10
    for i in ids:
        o = cat.get_offer(i)
        assert not o.display_name.endswith(",")


def test_article_fallback_and_zero_price(cat):
    o = cat.get_offer("421463")
    assert o.vendor_code is None and o.article == "ID Store 421463"
    assert o.price is None
    r = cat.pick_offer(KES_STD, quantity=120, license_kind="new", term_months=12, org_type="commercial")
    assert r.offer.price is not None


def test_no_price_status(cat):
    r = cat.pick_offer("communigate-systems/communigate-systems-communigate-pro-smb-connect-promo-oneserver", quantity=50)
    assert r.status == "no_price" and r.total is None and r.offer is not None


def test_categories(cat):
    cs = cat.categories()
    assert cs and all(c.n_offers > 0 for c in cs)
    assert any("Импортозамещение" in c.path for c in cs)


def test_json_dump(cat):
    r = cat.pick_offer(KES_STD, quantity=50, license_kind="new", term_months=12, org_type="commercial")
    d = r.model_dump(mode="json")
    assert d["total"] == "135765.00" or d["total"] == "135765.0" or d["total"].startswith("135765")


@pytest.mark.slow
def test_full_analogs_mdaemon_communigate(full_cat):
    hits = full_cat.analogs("alt-n-technologies-ltd/mdaemon-messaging-server", russian_only=True)
    assert hits and all(h.is_russian for h in hits)
    assert "communigate" in hits[0].title.lower()


@pytest.mark.slow
def test_full_lookup_twelve_codes_in_order(full_cat):
    codes = ["KL4863RAQFS", "kl4500ra*fs", "4986", "https://store.softline.ru/kaspersky/kl4863laqfs-4986/",
             "/redsoft/red-os-1/", "MDaemon Messaging Server", "ID Store 19574", "LBW-BK-12M-10-A3",
             "kl4863raq", "zzz-nothing", "/basealt/alt11-0100w1/", "Р7-Офис"]
    hits = full_cat.lookup(codes)
    assert [h.code for h in hits] == codes
    assert [h.status for h in hits].count("found") == 11
    assert hits[4].lines[0].title == "РЕД ОС"
