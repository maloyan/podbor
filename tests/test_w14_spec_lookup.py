"""Wave 14, round R05 (item 1 + batch 2 A): a list row uses the SAME lookup as a single request.

Texts are paraphrases; articles, offer ids and prices are real feed data (var/catalog.sqlite)."""
from __future__ import annotations

from pathlib import Path

import pytest

from app.agent import spec

DB = Path(__file__).resolve().parent.parent / "var" / "catalog.sqlite"
real = pytest.mark.skipif(not DB.exists(), reason="needs var/catalog.sqlite")


@pytest.fixture(scope="module")
def cat():
    from app.catalog.store import Catalog

    return Catalog(str(DB))


def _rows(cat, text):
    d = spec.detect(text)
    assert d is not None
    return spec.resolve(cat, d["items"])


# ---------------------------------------------------------------- parse (no catalog)

def test_article_with_underscore_and_cyrillic_lookalikes_is_one_article():
    r = spec.parse_row("ASCON_ОО-0069788 x 2")  # Cyrillic «О» twice
    assert r["article"] == "ASCON_OO-0069788"
    assert r["quantity"] == 2


def test_cyrillic_lookalike_inside_an_article_is_normalised_to_latin():
    r = spec.parse_row("KL4863RАQFS x 3")  # Cyrillic «А»
    assert r["article"] == "KL4863RAQFS"


def test_russian_word_with_a_number_is_not_touched():
    r = spec.parse_row("Компас-3D v23 x 2")
    assert "Компас" in (r["name"] or "")


def test_physical_server_is_not_a_private_person_offer():
    """Batch 2 F: «для физического сервера» is a deployment, not «для физических лиц» (Кибер Бэкап, 418697)."""
    assert not spec.HOME_RE.search("Кибер Бэкап Стандартная (лицензия для коммерческих организаций), для физического сервера")
    assert spec.HOME_RE.search("лицензия для физических лиц")
    assert spec.HOME_RE.search("для физического лица")


def test_prose_rows_are_no_list():
    rows = [{"status": "not_found", "in": {"article": None}}, {"status": "not_found", "in": {"article": None}}]
    assert spec.is_prose_list(rows)
    assert not spec.is_prose_list(rows + [{"status": "exact", "in": {"article": None}}])
    assert not spec.is_prose_list([{"status": "not_found", "in": {"article": "KL4863RAQFS"}}])


# ---------------------------------------------------------------- with the catalog

@real
def test_letters_only_article_is_looked_up(cat):
    rows = _rows(cat, "INT-RRS-PL x3\nKL4863RAQFS x 50")
    r = rows[0]
    assert r["status"] == "exact" and r["offer_id"] == "356349"
    assert str(r["total"]).startswith("81900")  # 27 300 × 3


@real
def test_underscore_cyrillic_article_in_a_list_is_found(cat):
    rows = _rows(cat, "ASCON_ОО-0069788 x 1\nKL4863RAQFS x 50")
    assert rows[0]["status"] in ("exact", "check") and rows[0]["offer_id"] == "317149"


def test_model_number_before_x_count_is_not_the_quantity():
    r = spec.parse_row("процессор EPYC 9825 x 2")
    assert r["quantity"] == 2 and "9825" in r["name"]


@real
def test_another_model_is_not_a_close_match(cat):
    """«EPYC 9825» is not «EPYC 9174F»: a row whose model number the offer lacks is no match (juror R05)."""
    rows = _rows(cat, "процессор EPYC 9825 x 2\nKL4863RAQFS x 50")
    assert rows[0]["status"] == "not_found" and not rows[0]["offer_id"]
    assert rows[1]["status"] == "exact"


@real
def test_astra_voronezh_server_row_is_not_absent(cat):
    rows = _rows(cat, "Astra Linux Special Edition, версия Воронеж, серверная, базовая ТП на 1 год, 1 шт.\n"
                      "KL4863RAQFS x 50")
    r = rows[0]
    assert r["status"] in ("exact", "check"), r
    assert r["offer_id"] and r["unit_price"]
    assert "Воронеж" in (cat.get_offer(r["offer_id"]).name or "")
