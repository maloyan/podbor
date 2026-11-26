"""Specification check, part 2: each row against the real catalog (var/catalog.sqlite). Expected numbers were read
from the feed of 2026-11-25 (offers 4986, 496198, 380385)."""
from decimal import Decimal

from app.agent import spec
from tests.fixtures.catalog_fixtures import full_cat  # noqa: F401


def row(cat, line, n=1):
    return spec.resolve_row(cat, spec.parse_row(line), n)


def test_band_line_is_exact(full_cat):
    r = row(full_cat, "KL4863RAQFS - 50 шт")
    assert r["status"] == "exact" and r["offer_id"] == "4986"
    assert Decimal(r["unit_price"]) == Decimal("2715.30") and Decimal(r["total"]) == Decimal("135765.00")
    assert "50–99" in r["note"]


def test_pack_with_reserve(full_cat):
    r = row(full_cat, "LBW-BC-12M-25-A3 на 20 ПК")
    assert r["status"] == "exact" and r["offer_id"] == "496198"
    assert r["quantity"] == 1 and r["covers"] == 25
    assert Decimal(r["total"]) == Decimal("42934.78") and r["note"] == "пакет на 25, с запасом"


def test_article_with_quantity_outside_its_band_is_check_with_the_right_article(full_cat):
    r = row(full_cat, "KL4863RAKFS 50 шт")  # the 10-14 nodes article for 50 nodes
    assert r["status"] == "check" and r["slot"] == "quantity"
    assert "KL4863RAQFS" in r["ask"]
    new = spec.apply_answer(full_cat, r, "да")
    assert new["status"] == "exact" and new["offer_id"] == "4986"


def test_made_up_article_is_not_found(full_cat):
    r = row(full_cat, "XYZ-99999-ZZ 3 шт")
    assert r["status"] == "not_found" and r["total"] is None


def test_no_price_article(full_cat):
    r = row(full_cat, "AAA-10624 10 шт")  # Microsoft 365 Бизнес базовый: all offers of the article have no price
    assert r["status"] == "no_price" and r["total"] is None and r["offer_id"]


def test_plain_article_three_keys(full_cat):
    r = row(full_cat, "FQC-10572 3 шт")
    assert r["status"] == "exact" and Decimal(r["total"]) == Decimal("91344")


def test_name_line_with_defaults(full_cat):
    r = row(full_cat, "Kaspersky Endpoint Security для бизнеса Стандартный — 30 шт")
    assert r["status"] == "exact" and Decimal(r["total"]) == Decimal("84402.00")
    assert "по умолчанию" in (r["note"] or "")


def test_per_administrator_product_needs_unit(full_cat):
    r = row(full_cat, "AnyDesk Standard на 1 год — 5 рабочих мест")
    assert r["status"] == "needs_unit" and r["total"] is None and r["unit_price"]
    assert "администратор" in r["ask"].lower()
    new = spec.apply_answer(full_cat, r, "2")
    assert new["status"] == "exact" and Decimal(new["total"]) == Decimal(new["unit_price"]) * 2


def test_unknown_product_name_is_not_found(full_cat):
    r = row(full_cat, "Супер Антивирус Плюс Галактика — 5 шт")
    assert r["status"] == "not_found"


def test_table_and_text(full_cat):
    items = spec.detect("KL4863RAQFS - 50 шт\nLBW-BC-12M-25-A3 на 20 ПК\nXYZ-99999-ZZ 3 шт\nAAA-10624 10 шт")["items"]
    rows = spec.resolve(full_cat, items)
    assert [r["status"] for r in rows] == ["exact", "exact", "not_found", "no_price"]
    text = spec.answer_text(rows)
    assert text.startswith("Сверил 4 позиции: точно 2")
    assert "нет в каталоге 1" in text and "цена по запросу 1" in text
    assert "178 699,78 ₽" in text  # 135765.00 + 42934.78
    t = spec.table(rows)
    assert t["exact_total"] == "178699.78" and len(t["rows"]) == 4
    assert t["rows"][2]["total"] is None and t["rows"][0]["url"].startswith("https://")
    kp = spec.kp_rows(full_cat, rows)
    assert [k["offer_id"] for k in kp] == ["4986", "496198"]
    assert sum(k["total"] for k in kp) == Decimal("178699.78")
    assert spec.handoff_code(rows) == "low_confidence"
    assert "не вошли в кп" in spec.not_in_kp(rows).lower()


def test_pack_article_with_pieces_counts_packs(full_cat):
    one = row(full_cat, "LBW-BC-12M-50-A3 1 шт")
    assert one["status"] == "exact" and one["note"] == "пакет на 50" and Decimal(one["total"]) == Decimal("80818.40")
    two = row(full_cat, "LBW-BC-12M-50-A3 — 2 шт")
    assert two["quantity"] == 2 and Decimal(two["total"]) == Decimal("161636.80") and two["note"] == "пакет на 50 × 2"
