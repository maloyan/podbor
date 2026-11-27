"""Wave 12: catalog side of the false «нет в каталоге / нет срока / цена по запросу» (juror rounds R04b).

Client texts are paraphrases; product names, offer ids and prices are real feed data (var/catalog.sqlite)."""
from __future__ import annotations

from pathlib import Path

import pytest

from app.catalog import names as N
from app.catalog import search as S

DB = Path(__file__).resolve().parent.parent / "var" / "catalog.sqlite"
real = pytest.mark.skipif(not DB.exists(), reason="needs var/catalog.sqlite")


@pytest.fixture(scope="module")
def cat():
    from app.catalog.store import Catalog

    return Catalog(str(DB))


# ---------------------------------------------------------------- ingest rules: terms (no DB)

def test_perpetual_right_is_perpetual():
    name = ("АО «Р7» «Р7-Офис» для юридических лиц (лицензия Профессиональный, Десктопная версия Про), на 1 год с "
            "правом бессрочного")
    assert N.term_months(name, {"Срок действия": ["12 мес."]}) == 0
    assert N.perpetual_right(name)
    assert N.term_months("Granulex Insight (лицензия на 1 год с правом последующего бессрочного использования)", {}) == 0
    assert "с правом бессрочного использования" in N.PERPETUAL_RIGHT_TEXT


@pytest.mark.parametrize("name,months", [
    ("Kaiten (версия Стандарт), 1 год", 12),
    ("Kaiten (версия Бизнес), 2 года", 24),
    ("Kaiten (версия Стандарт), 3 года", 36),
    ("Digt КриптоАРМ (лицензия Mobile), годовая", 12),
    ("Microsoft Windows 11 Pro, Электронная лицензия", None),
    ("Kaiten (версия Стандарт), 3 месяца", 3),
])
def test_term_words_without_na(name, months):
    assert N.term_months(name, {}) == months


# ---------------------------------------------------------------- search normalisation (no DB)

def test_installation_package_is_installation_kit():
    assert "комплект" in S.query_tokens(S.normalize_query("установочный пакет континент tls-клиент"))
    assert S.normalize_query("лицензии на 10 ПК пакетом") == "лицензии на 10 ПК пакетом"


def test_concurrent_alias():
    assert "concurrent" in S.variants("конкурентные")


# ---------------------------------------------------------------- pack claims (no DB)

def test_pack_claim_ok():
    packs = [{"price_unit": "per_pack", "pack_size": 10, "band_from": None, "band_to": 10},
             {"price_unit": "per_pack", "pack_size": 25, "band_from": None, "band_to": 25}]
    assert not N.pack_claim_ok(packs, 3)
    assert N.pack_claim_ok(packs, 10)
    band = [{"price_unit": "per_unit", "pack_size": None, "band_from": 1, "band_to": 50}]
    assert N.pack_claim_ok(band, 3)
    assert not N.pack_claim_ok([{"price_unit": "per_unit", "pack_size": None, "band_from": 10, "band_to": 14}], 3)


# ---------------------------------------------------------------- real catalog

@real
def test_kontinent_tls_installation_kit_is_priced(cat):
    hits = cat.search_lines("установочный пакет континент tls-клиент", limit=3)
    assert hits and hits[0].line_id == "kod-bezopasnosti/континент-tls" and hits[0].n_priced > 0
    best = cat.priced_offers_like(hits[0].line_id, "установочный пакет континент tls-клиент", limit=3)
    assert best and best[0].id in {"468273", "468274", "468275", "468276"}


@real
def test_contentreader_concurrent_line_is_found(cat):
    hits = cat.search_lines("contentreader pdf 16 конкурентные лицензии", limit=4)
    assert hits and hits[0].line_id.startswith("contentai/contentreader-pdf-16")
    assert any(h.line_id == "contentai/contentreader-pdf-16-business" for h in hits[:2])


@real
def test_drweb_desktop_suite_is_workstation_line(cat):
    hits = cat.search_lines("Dr.Web Desktop Security Suite на 20 ПК", limit=4)
    assert hits and cat.article_family(hits[0].line_id) == "workstation"
    assert all(cat.article_family(h.line_id) != "gateway" for h in hits[:2])
    assert cat.article_family("drweb/dr.web-gateway-security-suite") == "gateway"


@real
def test_exchange_se_is_an_absent_edition(cat):
    hits = cat.search_lines("Exchange SE, сможете поставить?", limit=4)
    assert hits and hits[0].edition_absent and hits[0].edition_absent.lower() == "se"
    assert "exchange" in (hits[0].closest or "").lower()


@real
def test_same_line_priced_for_a_version_not_in_feed(cat):
    ids = [o.id for o in cat.same_line_priced("криптоарм лицензия версии 6", limit=3)]
    assert "525279" in ids and "525278" in ids


@real
def test_mathcad_has_no_three_seat_pack(cat):
    offers = cat.offer_dicts("ptc/ptс-mathcad")
    assert offers and not N.pack_claim_ok(offers, 3, per_unit_ok=False)
    assert N.pack_claim_ok(offers, 10, per_unit_ok=False)


@real
def test_astra_se_is_not_an_absent_edition(cat):
    hits = cat.search_lines("Astra Linux SE 1.8 Воронеж", limit=3)
    assert hits and not hits[0].edition_absent
