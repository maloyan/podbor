"""Fix wave 2: defects found by the jurors and the eval run, reproduced on real feed offers.

Offers come from tests/fixtures/feed_small.xml (make_fixture.py IDS + buckets). Price facts: docs/PRICE_UNIT.md.
"""
from decimal import Decimal

import pytest

from tests.fixtures.catalog_fixtures import cat, full_cat, small_db  # noqa: F401

KES_STD = "kaspersky/kaspersky-endpoint-security-для-бизнеса-стандартный"
KSOS = "kaspersky/kaspersky-small-office-security"
MDAEMON = "alt-n-technologies-ltd/mdaemon"
MDAEMON_MS = "alt-n-technologies-ltd/mdaemon-messaging-server"


# ---------- 1. price unit ----------
def test_visio_three_is_three_units(cat):
    o = cat.get_offer("473586")
    assert o.price_unit == "per_unit" and o.pack_size is None
    r = cat.pick_offer(o.line_id, quantity=3)
    assert r.status == "exact", r.explain
    assert (r.quantity, r.covers, r.price_unit) == (3, 3, "per_unit")
    assert r.unit_price == Decimal("49382") and r.total == Decimal("148146.00")
    assert r.explain


def test_norton_range_50_99_is_per_user(cat):
    o = cat.get_offer("228244")
    assert (o.price_unit, o.band_from, o.band_to, o.pack_size) == ("per_unit", 50, 99, None)
    r = cat.price_offer("228244", 60)
    assert r.status == "no_price" and (r.quantity, r.covers) == (60, 60)


def test_pack_covers_seats_and_buys_one(cat):
    r = cat.price_offer("5317", 8)  # Dr.Web «на 10 ПК», от 1 до 1 шт.
    assert r.status == "exact"
    assert (r.quantity, r.covers, r.price_unit) == (1, 10, "per_pack")
    assert r.total == Decimal("20204.60")
    assert "Пакет на 10" in r.explain


def test_35_users_take_the_40_pack(cat):
    r = cat.pick_offer(MDAEMON, quantity=35, license_kind="new", term_months=24)
    assert r.status == "exact", r.explain
    assert (r.quantity, r.covers) == (1, 40)
    assert r.offer.id == "477653" and r.total == Decimal("141512.00")
    assert "40" in r.explain


# ---------- 2. price_offer ----------
def test_price_offer_statuses(cat):
    assert cat.price_offer("4986", 50).status == "exact"
    assert cat.price_offer("4986", 50).total == Decimal("2715.30") * 50
    assert cat.price_offer("421463", 120).status == "no_price"
    out = cat.price_offer("4986", 120)  # band 50..99
    assert out.status == "quantity_out_of_band"
    assert "413711" in out.nearest["offer_ids"]
    assert out.candidates and out.candidates[0].status == "exact"
    assert cat.price_offer("999999999").status == "no_match"


def test_price_offer_pack_too_small_points_to_the_right_pack(cat):
    r = cat.price_offer("5317", 50)  # pack of 10, quantity fixed at 1
    assert r.status == "quantity_out_of_band" and "Этот пакет" in r.explain
    assert "5320" in r.nearest["offer_ids"]  # «на 50 ПК», org_type unknown in the feed


def test_price_offer_without_quantity_uses_the_minimum(cat):
    r = cat.price_offer("4986")
    assert r.status == "exact" and r.quantity == 50


# ---------- 3. lookup ----------
ARTICLES = ["KL4863RAQFS", "EP2-07167", "KL4546RAEFS", "KL4141RCEFS", "ASCON_ОО-0072240"]


def test_lookup_five_articles_each_with_line_and_price_status(cat):
    hits = cat.lookup(ARTICLES)
    assert [h.status for h in hits] == ["found"] * 5
    for h in hits:
        assert h.offers and h.line is not None and h.price_status in ("priced", "no_price", "mixed")
        assert not h.fuzzy


@pytest.mark.parametrize("typo,article", [
    ("KL4863RAQF5", "KL4863RAQFS"),  # one wrong character
    ("EP2-0767", "EP2-07167"),  # one missing character
    ("KL4141RCEFSS", "KL4141RCEFS"),  # one extra character
])
def test_lookup_typo_is_fuzzy(cat, typo, article):
    h = cat.lookup([typo])[0]
    assert h.status == "found" and h.fuzzy, h
    assert article in [o.vendor_code for o in h.offers]


@pytest.mark.parametrize("variant,article", [
    ("kl4141rсеfs", "KL4141RCEFS"),  # Cyrillic с, е
    ("ASCON_OO-0072240", "ASCON_ОО-0072240"),  # Latin O for the Cyrillic О of the feed
    ("EP207167", "EP2-07167"),  # no dash
])
def test_lookup_lookalike_letters_and_separators_are_exact(cat, variant, article):
    h = cat.lookup([variant])[0]
    assert h.status == "found" and not h.fuzzy
    assert h.offers[0].vendor_code == article


# ---------- 4. edition, support, purpose ----------
def test_astra_edition_synonym_selects_voronezh(cat):
    line = cat.get_offer("488805").line_id
    m = cat.line_variants(line, edition="Усиленный")
    assert m.status == "ok"
    assert m.dimensions["edition"] == ["Воронеж"]
    assert m.n_offers < cat.line_variants(line).n_offers


def test_astra_slots_select_488805(cat):
    o = cat.get_offer("488805")
    r = cat.pick_offer(o.line_id, edition="Усиленный", support_level="Привилегированная", support_months=24,
                       purpose="Сервер с 2 сокетами + ВМ", delivery="electronic", term_months="бессрочная")
    assert r.status == "exact", (r.explain, r.split_slot, r.split_values)
    assert r.offer.id == "488805"


def test_red_os_edition_support_and_purpose_are_separate(cat):
    m = cat.line_variants("redsoft/ред-ос")
    assert all("уровень" not in str(v) for v in m.dimensions["edition"])
    assert set(m.dimensions["support_level"]) >= {"Стандартная", "Расширенная"}
    r = cat.line_variants("redsoft/ред-ос", edition="Сертифицированная", support_level="Стандартная", term_months=12)
    assert r.status == "ok" and r.n_offers <= 2


def test_alt_architecture_from_name(cat):
    m = cat.line_variants("basealt/альт-рабочая-станция-11", arch="ARMv8")
    assert m.status == "ok" and m.n_offers == 4
    assert all("ARMv8" in (o.arch or "") for o in m.offers)


# ---------- 5. hardware and simple goods ----------
def test_rutoken_100_pieces(cat):
    r = cat.price_offer("434393", 100)
    assert r.status == "exact" and r.quantity == 100 and r.total == Decimal("218500.00")
    r = cat.pick_offer(cat.get_offer("224311").line_id, quantity=100)  # Рутокен ОТР, «цена за 1 лицензию»
    assert r.status == "exact" and r.quantity == 100 and r.total == r.unit_price * 100


def test_rutoken_line_with_different_goods_asks_the_variant(cat):
    r = cat.pick_offer(cat.get_offer("434393").line_id, quantity=100)
    assert r.status == "ambiguous" and r.split_slot == "variant"
    assert r.candidates and all(c.quantity == 100 for c in r.candidates)


def test_hardware_any_quantity(cat):
    import sqlite3

    oid = sqlite3.connect(cat.path).execute(
        "SELECT id FROM offers WHERE product_type='hardware' AND price IS NOT NULL LIMIT 1").fetchone()[0]
    r = cat.price_offer(oid, 100)
    assert r.status == "exact" and r.quantity == 100 and r.covers is None
    assert r.total == r.unit_price * 100


# ---------- 6. search ----------
SEARCH = [
    ("kaspersky small office security", "Kaspersky Small Office Security"),
    ("kasperskiy endpoint", "Kaspersky Endpoint Security"),
    ("red os", "РЕД ОС"),
    ("alt linux workstation", "Альт Рабочая станция"),
    ("myoffice standard", "МойОфис Стандартный"),
    ("astra linux special edition", "Astra Linux Special Edition"),
    ("майкрософт офис", "Microsoft Office"),
    ("автокад", "AutoCAD"),
    ("битрикс24", "Битрикс24"),
    ("крипто про csp", "КриптоПро CSP"),
    ("рутокен", "Рутокен"),
]


@pytest.mark.parametrize("query,title", SEARCH)
def test_search_reaches_line_in_top3(cat, query, title):
    titles = [h.title for h in cat.search_lines(query, limit=3)]
    assert any(title.lower() in t.lower() for t in titles), (query, titles)


@pytest.mark.slow
@pytest.mark.parametrize("query,title", SEARCH + [("виндовс 11 про", "Windows 11 Pro")])
def test_full_search_reaches_line_in_top3(full_cat, query, title):
    titles = [h.title for h in full_cat.search_lines(query, limit=3)]
    assert any(title.lower() in t.lower() for t in titles), (query, titles)


def test_line_titles_are_clean(cat):
    titles = [h.title for h in cat.search_lines("communigate", limit=8)]
    assert titles and not any(t.startswith("СБК ") or "Systems CommuniGate" in t for t in titles), titles


# ---------- 7. Russian source ----------
def test_russian_source_is_a_sentence_with_a_url(cat):
    line = cat.search_lines("kaspersky endpoint security стандартный", limit=1)[0]
    assert line.russian_source.startswith("Лаборатория Касперского — российский разработчик")
    assert line.russian_url == "https://reestr.digital.gov.ru/reestr/?PROD_NAME=Kaspersky"
    o = cat.get_offer("488805")  # holds the registry number 369
    assert o.russian_source == "Запись № 369 в реестре российского ПО"
    assert o.russian_url.endswith("?PROD_REESTR_NUM=369")
    assert ".yaml" not in (o.russian_source + line.russian_source)


# ---------- 8. contradictions ----------
def test_perpetual_for_a_term_only_line_is_no_match(cat):
    o = cat.get_offer("503609")
    r = cat.pick_offer(o.line_id, quantity=5, term_months=0)
    assert r.status == "no_match" and r.offer is None
    assert 0 not in r.nearest["term_months"] and 12 in r.nearest["term_months"]
    m = cat.line_variants(o.line_id, term_months=0)
    assert m.status == "no_match" and 0 not in m.nearest["term_months"]


def test_renewal_for_a_new_only_line_is_no_match(cat):
    line = cat.get_offer("473586").line_id  # Visio 2024: only new licences
    r = cat.pick_offer(line, quantity=3, license_kind="renewal")
    assert r.status == "no_match" and r.nearest["license_kind"] == ["new"]


def test_office_home_is_not_offered_for_a_subscription(cat):
    # Juror case: card 473568 (Office для дома 2024, бессрочная) for a request with a 12-month term.
    r = cat.pick_offer(cat.get_offer("473568").line_id, quantity=1, term_months=12, family=False)
    assert r.status == "no_match" and r.offer is None


# ---------- 9. buyer ----------
def test_buyer_field(cat):
    o = cat.get_offer("488805")
    assert o.buyer == "legal" and "юридических" in o.buyer_note
    assert cat.get_offer("473586").buyer is None


# ---------- A. family ----------
def test_mdaemon_family_25_users_new_year(cat):
    assert cat.get_line(MDAEMON).family_id == cat.get_line(MDAEMON_MS).family_id
    r = cat.pick_offer(MDAEMON, quantity=25, license_kind="new", term_months=12)
    assert r.status == "exact", r.explain
    assert r.offer.id == "19577" and r.line_id == MDAEMON_MS
    assert (r.quantity, r.covers, r.total) == (1, 30, Decimal("87396.00"))
    m = cat.family_variants(MDAEMON, license_kind="new", term_months=12)
    assert m.status == "ok" and MDAEMON_MS in m.lines_used
    m = cat.line_variants(MDAEMON, license_kind="new", term_months=12)
    assert m.status == "ok" and m.lines_used == [MDAEMON_MS]


# ---------- B. actionable ambiguous ----------
def test_ksos_5_pcs_one_year_splits_pack_against_seats(cat):
    r = cat.pick_offer(KSOS, quantity=5, license_kind="new", term_months=12)
    assert r.status == "ambiguous" and r.split_slot == "band"
    totals = {c.offer.vendor_code: c.total for c in r.candidates}
    assert totals["KL4546RAEFS"] == Decimal("11214.00")
    assert totals["KL4141RCEFS"] == Decimal("6739.20")


def test_ksos_5_pcs_two_years_exact(cat):
    r = cat.pick_offer(KSOS, quantity=5, license_kind="new", term_months=24)
    assert r.status == "exact" and r.offer.vendor_code == "KL4546RAEDS"
    assert r.total == Decimal("17941.50")


def test_astra_orel_3_workstations_splits_support(cat):
    line = cat.get_offer("489919").line_id
    r = cat.pick_offer(line, quantity=3, edition="Орёл", purpose="Рабочая станция")
    assert r.status == "ambiguous" and r.split_slot in ("support_level", "support_months")
    assert 1 <= len(r.split_values) <= 6 and r.candidates and len(r.candidates) <= 4
    assert all(c.unit_price is not None for c in r.candidates)
    r = cat.pick_offer(line, quantity=3, edition="Орёл", purpose="Рабочая станция", support_level="Стандартная",
                       support_months=12)
    assert r.status == "exact" and r.offer.id == "489919" and r.total == Decimal("36000.00")


# ---------- C. look-alike letters in names ----------
def test_kompas_latin_a_in_the_feed_name(cat):
    h = cat.lookup(["компас-строитель v23"])[0]
    assert h.status == "found"
    assert {"534943", "534944"} <= {o.id for o in h.offers}


# ---------- D. need proposals ----------
def test_need_variants_two_vendors_priced(cat):
    res = cat.need_variants([650, 687], quantity=50)
    assert len(res) == 2 and all(r.status == "exact" for r in res)
    assert len({r.offer.vendor for r in res}) == 2
    assert all(r.covers is None or r.covers >= 50 for r in res)
    dw = [r for r in res if r.offer.vendor == "Доктор Веб"]
    assert dw and dw[0].total == Decimal("80818.40") and dw[0].quantity == 1


# ---------- E. analogs ----------
def test_analogs_of_ms_office_are_office_suites(cat):
    line = cat.get_offer("473568").line_id
    hits = cat.analogs(line, russian_only=True)
    titles = " ".join(h.title for h in hits).lower()
    assert hits and "workspad" not in titles
    assert "мойофис" in titles or "р7" in titles


# ---------- F. dimension values exist ----------
@pytest.mark.parametrize("line_id,slots", [
    (KES_STD, {}), (KES_STD, {"license_kind": "new"}), (KSOS, {"term_months": 24}),
    ("redsoft/ред-ос", {"support_level": "Стандартная"}), (MDAEMON, {"license_kind": "new"}),
])
def test_dimension_values_exist_for_remaining_offers(cat, line_id, slots):
    from app.catalog.variants import _apply_slots, _distinct

    m = cat.line_variants(line_id, family=False, **slots)
    rem, failed, _, _ = _apply_slots(cat._offers_of(line_id), slots)
    assert not failed
    for d, vals in m.dimensions.items():
        assert vals == _distinct(rem, d), d
