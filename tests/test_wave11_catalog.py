"""Wave 11, fork A: catalog and specification fixes from the juror round R04 (2026-11-27).

Client texts are paraphrases; product names, offer ids and prices are real feed data (var/catalog.sqlite)."""
from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from app.agent import spec
from app.catalog import outside, units

DB = Path(__file__).resolve().parent.parent / "var" / "catalog.sqlite"
real = pytest.mark.skipif(not DB.exists(), reason="needs var/catalog.sqlite")


@pytest.fixture(scope="module")
def cat():
    from app.catalog.store import Catalog

    return Catalog(str(DB))


# ---------------------------------------------------------------- item 3: outside class-mates

@real
def test_every_outside_class_has_two_priced_lines_or_is_marked_empty(cat):
    bad = []
    for cid, cls in outside.load_outside()["classes"].items():
        lines = cat.class_lines(cid, quantity=None)
        if cls.get("none"):
            assert not lines, cid
            assert cls.get("none_note"), cid
            continue
        if sum(1 for h in lines if h.n_priced) < 2:
            bad.append(cid)
    assert not bad, f"classes with < 2 priced lines and no «none» flag: {bad}"


@real
def test_every_outside_product_points_to_a_known_class():
    classes = outside.load_outside()["classes"]
    assert all(p["class"] in classes for p in outside.load_outside()["products"])


@real
def test_notion_gets_collaboration_products_not_a_holding_cms_or_cad(cat):
    hit = cat.outside_class("Notion Business на 20 человек", quantity=20)
    assert hit is not None and hit.lines
    for h in hit.lines:
        t = (h.title + " " + h.category_path).lower()
        assert "холдинг" not in t and "enterprise" not in t and "сапр" not in t and "studiocs" not in t, h.title
        if h.price_for_quantity is not None:
            assert h.price_for_quantity < Decimal("5000000"), (h.title, h.price_for_quantity)


@real
def test_internet_control_server_gets_web_filtering_products(cat):
    hit = cat.outside_class("интернет контроль сервер стоимость на 35 подключений?", quantity=35)
    assert hit is not None
    titles = " ".join(h.title.lower() for h in hit.lines)
    assert "usergate" in titles or "traffic inspector" in titles or "netpolice" in titles, titles
    assert "vpn" not in titles and "inter-pro" not in titles


@real
@pytest.mark.parametrize("cid", ["webfilter", "wiki", "project", "vdi", "pdf", "bi", "remote"])
def test_class_mates_are_software_with_a_sane_price_band(cat, cid):
    lines = cat.class_lines(cid, quantity=None)
    assert lines, cid
    for h in lines:
        assert not any(w in h.category_path for w in ("Комплектующие", "Компьютерная периферия", "Корпуса")), h.title
    prices = sorted(h.price_min for h in lines if h.price_min)
    if len(prices) >= 3:
        med = prices[len(prices) // 2]
        assert all(p <= med * 20 for p in prices), (cid, prices)


@real
def test_class_mates_never_multiply_a_server_licence_by_people(cat):
    hit = cat.outside_class("нужен Tableau на 20 пользователей", quantity=20)
    assert hit is not None
    for h in hit.lines:
        assert h.unit_kind not in ("server", "core", "organization") or h.price_for_quantity is None, h.title


# ---------------------------------------------------------------- item 2: unit kinds and the unit gate

@pytest.mark.parametrize("name,kind", [
    ("Группа Астра Балансировщик нагрузки Термидеск Коннект (бессрочные лицензии), Лицензия на Балансировщик нагрузки",
     "server"),
    ("1С-Битрикс: Enterprise (холдинг), на 12 месяцев", "organization"),
    ("1С-Битрикc: Управление сайтом - Бизнес", "organization"),
])
def test_server_side_and_site_licences_have_their_unit(name, kind):
    assert units.offer_unit(name, {}, None, "software", "", "")[0] == kind


@real
def test_load_balancer_is_never_multiplied_by_client_licences(cat):
    pr = cat.price_offer("486844", quantity=20)  # balancer, 1 025 000 ₽
    assert pr.total is None or pr.quantity in (None, 1)
    assert pr.needs_unit_count


@real
def test_bitrix_holding_is_never_multiplied_by_people(cat):
    pr = cat.price_offer("428799", quantity=20, quantity_unit="человек")
    assert pr.total is None and pr.needs_unit_count


@real
def test_vdi_connection_licences_still_multiply_by_twenty(cat):
    pr = cat.price_offer("540304", quantity=20)
    assert pr.status == "exact" and pr.total == Decimal("7600") * 20


@real
def test_server_licence_passes_with_a_server_count(cat):
    pr = cat.price_offer("486844", quantity=2, quantity_unit="сервера")
    assert pr.status == "exact" and pr.total == Decimal("1025000") * 2


# ---------------------------------------------------------------- item 6: HTML entities

@real
def test_html_entities_never_reach_a_name(cat):
    o = cat.get_offer("540304")
    assert "&quot;" not in o.name and "&quot;" not in (o.display_name or "")
    assert '"' in o.name or "«" in o.name


def test_ingest_unescapes_names():
    from app.catalog import ingest

    assert ingest.clean_text("вариант &quot;Termidesk VDI&quot; &amp; Co") == 'вариант "Termidesk VDI" & Co'


# ---------------------------------------------------------------- item 5: a two-row numbered list

NANO = ("Добрый день 1)\tправо на использование программы «Платформа nanoCAD 25» (основной модуль), локальная "
        "лицензия на 2 года 2)\tправо на использование «nanoCAD BIM СКС» 25 (основной модуль), локальная лицензия на "
        "2 года. Нужно КП на 2 продукта, закупка у единственного поставщика.")


def test_two_numbered_rows_on_one_line_are_a_list():
    d = spec.detect(NANO)
    assert d is not None and len(d["items"]) == 2
    assert all(r["term_months"] == 24 for r in d["items"])
    assert "nanocad" in d["items"][0]["name"].lower() and "скс" in d["items"][1]["name"].lower()


def test_kp_na_list_with_two_rows_is_a_list():
    d = spec.detect("КП на:\nKaspersky Endpoint Security Стандартный\nDr.Web Desktop Security Suite")
    assert d is not None and len(d["items"]) == 2


@real
def test_missing_version_is_said_in_the_row(cat):
    rows = spec.resolve(cat, spec.detect(NANO)["items"])
    assert len(rows) == 2
    for r in rows:
        assert r["status"] in ("check", "exact", "no_price")
        assert r["status"] != "exact" or "26" in str(r.get("note") or r.get("ask") or "")
        txt = " ".join(str(r.get(k) or "") for k in ("note", "ask"))
        assert "версии 25" in txt and "нет" in txt, r
    assert any("локальн" in str(r.get("name") or "").lower() for r in rows)


@real
def test_no_unspecified_option_in_any_row(cat):
    rows = spec.resolve(cat, spec.detect(NANO)["items"])
    for r in rows:
        assert not any(o.lower() in ("не указано", "не определено", "unknown", "") for o in r.get("options") or [])
        assert "не указано" not in str(r.get("ask") or "")


# ---------------------------------------------------------------- item 8: rows in = rows out, ID Store numbers

PHONE = "KL4869RAQFS 50 шт\nLBW-BK-12M-50-A3 1 шт\n240281 1 шт"


def test_store_id_row_is_a_row():
    d = spec.detect(PHONE)
    assert d is not None and len(d["items"]) == 3
    assert d["items"][2]["article"] in ("240281", "ID Store 240281")


@real
def test_store_id_row_resolves_to_the_offer(cat):
    rows = spec.resolve(cat, spec.detect(PHONE)["items"])
    assert len(rows) == 3
    assert rows[2]["offer_id"] == "240281"


def test_a_dropped_line_becomes_an_unparsed_row():
    text = "Нужно КП:\nKaspersky Endpoint Security Стандартный 30 шт\nastra linux 5\n- что-то по антивирусу для почты"
    d = spec.detect(text)
    assert d is not None
    assert len(d["items"]) == 3
    assert d["items"][-1].get("status") == "unparsed"


@real
def test_unparsed_row_keeps_its_status(cat):
    rows = spec.resolve(cat, [{"raw": "что-то по антивирусу", "name": "что-то по антивирусу", "quantity": None,
                               "article": None, "status": "unparsed"}])
    assert rows[0]["status"] == "unparsed"


@real
@pytest.mark.parametrize("row,bad", [("microsoft sql server 2016 2 шт", "egosecure"), ("windows 7 3 шт", "forefront")])
def test_check_candidate_shares_vendor_or_head_word(cat, row, bad):
    r = spec.resolve(cat, [spec.parse_row(row)])[0]
    assert bad not in str(r.get("name") or "").lower(), r


@real
def test_unit_from_other_offers_of_the_line_is_marked_line(cat):
    o = cat.get_offer("461790")  # Master PDF Editor subscription: its own name says no unit
    assert o.unit_source == "line"
