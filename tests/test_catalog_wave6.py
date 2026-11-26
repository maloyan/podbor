"""Fix wave 6: facts an owner-juror checked on the public stand (6 of 52 wrong, all from the catalog layer).

Item 1 finding (checked 2026-11-26 on the shop page of offer 38669, one GET): SPAMfighter Exchange tiers are the
cart bounds of `sales_notes` («Кол-во от 50 до 74 шт.»; page input 50..74, JSON-LD eligibleQuantity 50..74).
«К-во пользователей до» = 50 there is the LOWER bound of the tier, so 30 users = offer 38668 (25-49) at 3,034 ₽,
91,020 ₽, as the stand said; 38669 cannot be bought for 30. The real band bugs were elsewhere: an open top tier
«Кол-во от 2500 шт.» typed as a pack of 2500, and ladders «2 users», «3 users», «5 users and more» whose price falls
as the tier grows (a pack never costs less than a smaller pack: the price is per seat).
"""
import re
from collections import defaultdict
from decimal import Decimal

import pytest

from tests.fixtures.catalog_fixtures import cat, full_cat, small_db  # noqa: F401

SPAM = "spamfighter/exchange"
TEXT = "не знаю, что нужно, но хотим защитить почту и файлы на 50 сотрудников"


# ---------- 1. bands ----------
def test_spamfighter_30_users_is_tier_25_49_by_cart_bounds(cat):
    r = cat.pick_offer(SPAM, quantity=30, term_months=12)
    assert r.status == "exact" and r.offer.id == "38668"
    assert r.total == Decimal("91020.00") and r.quantity == 30
    assert "Диапазон 25-49 пользователей, цена за пользователя" in r.explain
    o = cat.get_offer("38669")  # the juror's pick: the shop sells it only for 50..74 seats
    assert (o.qty_min, o.qty_max) == (50, 74) and o.params["К-во пользователей до"] == ["50"]


@pytest.mark.parametrize("q,oid", [(49, "38668"), (50, "38669"), (2499, "38675"), (2500, "38676"), (3000, "38676"), (5, "38666")])
def test_spamfighter_tier_edges(cat, q, oid):
    r = cat.pick_offer(SPAM, quantity=q, term_months=12)
    assert r.status == "exact" and r.offer.id == oid
    assert r.price_unit == "per_unit" and r.total == r.offer.price * q


def test_open_top_tier_is_per_seat_not_a_pack(cat):
    o = cat.get_offer("38676")  # «Кол-во от 2500 шт.», page: 640 ₽/шт, quantity input 2500..9999
    assert o.price_unit == "per_unit" and o.pack_size is None and (o.qty_min, o.qty_max) == (2500, None)
    r = cat.price_offer("38676", 3000)
    assert r.total == Decimal("639") * 3000 and "Диапазон от 2500 пользователей" in r.explain


def test_falling_price_ladder_is_per_seat_upper_bound_tiers(cat):
    # FlashBack SDK 5: 2 users 216,774; 3 users 202,323; 4 users 173,419; 5 users and more 144,516
    tiers = {o.id: (o.band_from, o.band_to, o.price_unit) for o in cat._offers_of("blueberry-software/flashback-sdk-5")
             if o.license_kind == "new"}
    assert tiers["412163"] == (1, 2, "per_unit") and tiers["412164"] == (3, 3, "per_unit")
    assert tiers["412166"] == (5, None, "per_unit")  # «and more»: open
    r = cat.price_offer("412164", 3)
    assert r.status == "exact" and r.total == Decimal("202323") * 3
    assert cat.price_offer("412164", 4).status == "quantity_out_of_band"


def test_per_user_name_with_minimum(cat):
    r = cat.price_offer("490130", 60)  # «Minimum 50 users Yearly Plan per user»
    assert r.status == "exact" and r.price_unit == "per_unit" and r.total == Decimal("1621") * 60
    assert cat.price_offer("490130", 10).status == "quantity_out_of_band"


def _tier_groups(c):
    """Ladders with no explicit lower bound in sales_notes: «К-во пользователей до» or a tier in the name."""
    from app.catalog.names import name_pack
    from app.catalog.variants import _group_key

    rows = c._con().execute(
        "SELECT id, line_id, name, sales_notes, params_json FROM offers WHERE price IS NOT NULL AND "
        "(params_json LIKE '%К-во пользователей до%') AND (sales_notes IS NULL OR sales_notes NOT LIKE '%от % до %')").fetchall()
    ids = [r[0] for r in rows if '"К-во пользователей до"' in r[4] or name_pack(r[2])]
    groups = defaultdict(list)
    for oid in ids:
        o = c.get_offer(oid)
        groups[(o.line_id, re.sub(r"\d+", "#", o.name), _group_key(o))].append(o)
    return {k: v for k, v in groups.items() if len(v) >= 2}


def _oracle(offers, q):
    """Seats covered by the smallest covering tier: a per-seat tier whose bounds hold q covers q; a pack covers its size."""
    from app.catalog.variants import qty_bounds, seats_per_unit

    cov = [q for o in offers if o.price_unit == "per_unit" and qty_bounds(o)[0] <= q <= qty_bounds(o)[1]]
    cov += [seats_per_unit(o) or 1 for o in offers if o.price_unit == "per_pack" and (seats_per_unit(o) or 1) >= q
            and qty_bounds(o)[0] <= 1]
    return min(cov) if cov else None


def test_band_sweep_smallest_covering_tier_full_feed(full_cat):
    from app.catalog.variants import _by_quantity, priced, qty_bounds, seats_per_unit

    groups = _tier_groups(full_cat)
    assert len(groups) > 100
    checked = 0
    for offers in groups.values():
        for o in offers:
            up = qty_bounds(o)[1] if o.price_unit == "per_unit" else (seats_per_unit(o) or 1)
            if up >= 9999:
                continue
            for q in {up, up + 1, 1}:
                want = _oracle(offers, q)
                if want is None:
                    continue
                sel, fits, _ = _by_quantity(offers, q)
                assert sel, (o.id, q)
                best = min(sel, key=lambda x: (fits[x.id][1] or q, x.price))
                assert (fits[best.id][1] or q) == want, (o.id, q)
                r = priced(best, *fits[best.id])
                if best.price_unit == "per_unit":
                    assert r.quantity == q and r.total == best.price * q
                else:
                    assert r.quantity == 1 and r.total == best.price
                checked += 1
    assert checked > 1000


def test_no_pack_ladder_with_falling_price_left(full_cat):
    """A pack never costs less than a smaller pack of the same ladder: such ladders are per-seat tiers now."""
    rows = full_cat._con().execute(
        "SELECT line_id, name, price_num, pack_size, edition, license_kind, term_months, org_type FROM offers "
        "WHERE price_unit='per_pack' AND price_num>0 AND pack_size>1 AND (qty_max IS NULL OR qty_max=qty_min)").fetchall()
    g = defaultdict(list)
    for r in rows:
        g[(r[0], re.sub(r"\d+", "#", r[1]), *r[4:])].append(r)
    bad = [k for k, rs in g.items() if len(rs) >= 2 and len({r[3] for r in rs}) == len(rs)
           and all(b[2] < a[2] for a, b in zip(sorted(rs, key=lambda r: r[3]), sorted(rs, key=lambda r: r[3])[1:]))]
    assert bad == []
    assert full_cat._con().execute("SELECT count(*) FROM offers WHERE price_unit='per_pack' AND qty_min>1 AND qty_max IS NULL "
                                   "AND band_unit<>'nodes'").fetchone()[0] == 0


# ---------- 2. close match: buyable and new ----------
W11 = "microsoft/microsoft-windows-11-pro-fqc-10572"


def test_windows_10_pro_leads_to_priced_windows_11_pro(cat):
    assert cat.get_offer("353874").license_kind == "legalization"  # GGWA legalization, no price
    first = cat.search_lines("сколько стоит windows 10 pro?")[0]
    assert first.line_id == W11 and first.why == "новая версия того же продукта" and first.price_min == Decimal("30448")
    sim = cat.similar("сколько стоит windows 10 pro?")
    assert sim[0].line_id == W11 and sim[0].why == "новая версия того же продукта"
    r = cat.pick_offer("microsoft/windows-10-pro")
    assert r.nearest["newer_line_ids"][0] == W11 and "Новая версия того же продукта" in r.explain


def test_legalization_first_only_when_asked(cat):
    hits = cat.search_lines("windows 10 pro легализация")
    assert hits[0].line_id == "microsoft/windows-10-pro"


def test_office_2019_nearest_priced_new_is_2024_business(cat):
    got = cat.newer_priced("Office 2019")
    print("Office 2019 ->", [(h.title, h.price_min) for h in got])
    assert got[0].line_id == "microsoft/microsoft-office-для-дома-и-бизнеса-2024"
    assert all("office" in h.title.lower() and h.n_priced_new > 0 for h in got)
    assert cat.similar("Office 2019")[0].why == "новая версия того же продукта"  # not HP OfficeJet


def test_windows_server_2019_standard_nothing_newer_priced(cat):
    assert cat.newer_priced("Windows Server 2019 Standard") == []
    sim = cat.similar("Windows Server 2019 Standard")
    print("Windows Server 2019 Standard ->", [(h.title, h.n_priced) for h in sim])
    assert sim and all(h.n_priced == 0 for h in sim)
    assert all("server" in h.title.lower() for h in sim)  # no Windows 11 Pro for a server request


# ---------- 3. no renewal as an analog ----------
MP = "positive-technologies/maxpatrol-endpoint-protection-platform"


def test_renewal_only_line_has_no_new_price(cat):
    hits = cat.search_lines("maxpatrol", quantity=50)
    assert hits and all(h.n_priced > 0 and h.n_priced_new == 0 for h in hits)
    assert all(h.offer_for_quantity is None and h.note == "только продление/техподдержка" for h in hits)
    sim = cat.similar(MP, quantity=50)
    mp = [h for h in sim if h.line_id.startswith("positive-technologies/maxpatrol")]
    assert mp and all(h.offer_for_quantity is None and h.price_min is None and h.note for h in mp)
    ren = cat.similar(MP, quantity=50, license_kind="renewal")
    assert any(h.offer_for_quantity and cat.get_offer(h.offer_for_quantity).license_kind == "renewal" for h in ren)


def test_analogs_price_only_new_offers_full_feed(full_cat):
    for lid in ["kaspersky/kaspersky-endpoint-security-для-бизнеса-стандартный", MP]:
        hits = full_cat.analogs(lid, limit=10, quantity=50)
        for h in hits:
            if h.offer_for_quantity:
                assert full_cat.get_offer(h.offer_for_quantity).license_kind in ("new", "subscription", "other")
            if h.n_priced and not h.n_priced_new:
                assert h.note == "только продление/техподдержка"
        # renewal-only lines never rank before a line a new buyer can buy
        flags = [h.n_priced > 0 and h.n_priced_new == 0 for h in hits]
        assert flags == sorted(flags)


# ---------- 4. check scenario: 2 variants, each covers mail and files ----------
def _cats(c):
    return [x for n in c.need_categories(TEXT) for x in n.category_ids]


def test_check_scenario_two_suites_cover_mail_and_files(cat):
    res = cat.need_variants(_cats(cat), 50, 2, text=TEXT, must_cover=["почта", "файлы"])
    for r in res:
        print("variant:", r.line_id, r.offer.id, r.total, r.covers_needs, r.missing_needs)
    assert len(res) == 2 and len({r.offer.vendor for r in res}) == 2
    for r in res:
        assert r.status == "exact" and r.total is not None and (r.covers or 0) >= 50
        assert r.covers_needs == ["почта", "файлы"] and r.missing_needs == []
        assert r.offer.license_kind not in ("renewal", "crossgrade", "upgrade", "support")


def test_must_cover_reports_missing_need(cat):
    res = cat.need_variants(_cats(cat), 50, 2, text=TEXT, must_cover=["почта", "файловые серверы", "DLP"])
    assert res and all(r.missing_needs == ["DLP"] for r in res)
    three = cat.need_variants(_cats(cat), 50, 3, text=TEXT, must_cover=["рабочие станции"])
    flags = [bool(r.missing_needs) for r in three]
    assert flags == sorted(flags) and not flags[0]  # suites that cover first, a partial one says what it misses
    assert all(r.missing_needs == ["рабочие станции"] for r in three if r.missing_needs)


def test_russian_registry_no(cat):
    axiom = cat.get_line("axiomjdk/axiom-runtime-container-pro")  # offer 377116: registry record 16685
    assert axiom.russian_registry_no == "16685"
    kes = cat.get_line("kaspersky/kaspersky-endpoint-security-для-бизнеса-стандартный")
    assert kes.is_russian and kes.russian_registry_no is None  # Kaspersky offers have no registry param in the feed


# ---------- 5. vendor known, product not ----------
def test_vendor_known(cat):
    v = cat.vendor_known("Kaspersky NeuroShield")
    assert v is not None and "Касперск" in v.vendor and v.n_offers > 0 and v.n_priced > 0
    assert cat.search_lines("Kaspersky NeuroShield") == [] or all("neuroshield" not in h.title.lower()
                                                                 for h in cat.search_lines("Kaspersky NeuroShield"))
    assert cat.vendor_known("Zorblax Antivirus") is None
    assert cat.vendor_known("др веб").vendor == "Доктор Веб"


# ---------- 6. platform: «Exchange, Windows» never gets a Linux mail server ----------
def test_platforms_parsed_from_description_and_name(full_cat):
    o = full_cat.lookup(["KL4313RAQFS"])[0].offers[0]  # Kaspersky Security для почтовых серверов
    assert "Linux" in o.platforms and "Windows" not in o.platforms and not o.platform_unknown
    g = full_cat.lookup(["LBG-AC-12M-50-A3"])[0].offers[0]  # Dr.Web Gateway Security Suite: Russian Linux distros
    assert "Linux" in g.platforms and "Windows" not in g.platforms
    assert full_cat.get_offer("38669").platforms == ["Windows"]


def test_exchange_windows_scenario_full_feed(full_cat):
    cats = [x for n in full_cat.need_categories(TEXT) for x in n.category_ids]
    for kw in ({"platform": ["Exchange", "Windows"], "must_cover": ["почта", "файлы"]},
               {"hints": ["Exchange", "Windows"]}):  # the juror's path: the answer came as hints, needs from the text
        res = full_cat.need_variants(cats, 50, 2, text=TEXT, **kw)
        for r in res:
            print("Exchange/Windows:", r.offer.article, r.line_id, r.total, r.offer.platforms, r.covers_needs, r.missing_needs)
        assert len(res) == 2
        for r in res:
            assert "Windows" in r.offer.platforms or r.offer.platform_unknown
            assert r.offer.vendor_code not in ("KL4313RAQFS", "LBG-AC-12M-50-A3")
            assert r.covers_needs == ["почта", "файлы"] and r.missing_needs == []


def test_linux_hint_returns_linux_mail_products(full_cat):
    cats = [x for n in full_cat.need_categories(TEXT) for x in n.category_ids]
    res = full_cat.need_variants(cats, 50, 2, text=TEXT, platform=["Linux"], must_cover=["почта", "файлы"])
    for r in res:
        print("Linux:", r.offer.article, r.line_id, r.total, r.offer.platforms, r.covers_needs, r.missing_needs)
    assert res and all("Linux" in r.offer.platforms or r.offer.platform_unknown for r in res)
    # wave 7: a variant that misses a need is not a variant; the Linux mail server product comes as an item of a
    # bundle that covers mail AND files
    assert any(x.offer.vendor_code == "KL4313RAQFS" for r in res for x in [r, *r.bundle])
    assert all(not r.missing_needs for r in res)
    hits = full_cat.search_lines("Kaspersky Security для почтовых серверов", platform=["Exchange"])
    assert all(h.line_id != "kaspersky/kaspersky-security-для-почтовых-серверов" for h in hits)
    r = full_cat.pick_offer("kaspersky/kaspersky-security-для-почтовых-серверов", quantity=50, platform=["Windows"],
                            family=False)
    assert r.status == "no_match" and "Linux" in r.nearest["platforms"]
    fam = full_cat.pick_offer("kaspersky/kaspersky-security-для-почтовых-серверов", quantity=50, platform=["Windows"])
    offers = [fam.offer] if fam.offer else [c.offer for c in fam.candidates]
    assert offers and all(o.platform_unknown for o in offers)  # the Russian Edition sibling: no platform in the feed
    assert "Платформа в фиде не указана" in fam.explain
