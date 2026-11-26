"""Line search: client words -> the right product line in the top 3."""
import time

import pytest

from app.catalog.search import cyr2lat, lat2cyr, tokens, variants
from tests.fixtures.catalog_fixtures import cat, full_cat, small_db  # noqa: F401

CASES = [
    ("касперский эндпоинт стандартный", "kaspersky/kaspersky-endpoint-security-для-бизнеса-стандартный"),
    ("kaspersky endpoint security", "kaspersky/kaspersky-endpoint-security-для-бизнеса-"),
    ("мдемон", "alt-n-technologies-ltd/mdaemon"),
    ("ред ос", "redsoft/ред-ос"),
    ("альт рабочая станция", "basealt/альт-рабочая-станция"),
    ("мой офис", "ncloudtech/"),
    ("dr web", "drweb/"),
    ("астра линукс", "astralinux/"),
]


def test_translit_helpers():
    assert cyr2lat("касперский").startswith("kasper")
    assert lat2cyr("linux") == "линукс"
    assert tokens("Dr.Web МойОфис") == ["dr", "web", "мой", "офис"]
    assert "mdaemon" in variants("мдемон")


@pytest.mark.parametrize("query,prefix", CASES)
def test_fixture_lines_top3(cat, query, prefix):
    ids = [h.line_id for h in cat.search_lines(query, limit=3)]
    assert any(i.startswith(prefix) for i in ids), (query, ids)


def test_typo_fallback(cat):
    ids = [h.line_id for h in cat.search_lines("kasperski endpoit", limit=3)]
    assert any("kaspersky-endpoint" in i for i in ids), ids


def test_filters(cat):
    hits = cat.search_lines(None, russian_only=True, limit=50)
    assert hits and all(h.is_russian for h in hits)
    hw = cat.search_lines(None, product_type="hardware", limit=5)
    assert hw
    hits = cat.search_lines("офис", priced_only=True, limit=20)
    assert all(h.n_priced > 0 for h in hits)


def test_priced_available_rank_first(cat):
    hits = cat.search_lines("р7 офис", limit=8)
    assert hits
    hits = cat.search_lines("kaspersky", limit=8)
    assert hits[0].n_available > 0


@pytest.mark.slow
@pytest.mark.parametrize("query,prefix", CASES)
def test_full_lines_top3(full_cat, query, prefix):
    ids = [h.line_id for h in full_cat.search_lines(query, limit=3)]
    assert any(i.startswith(prefix) for i in ids), (query, ids)


@pytest.mark.slow
def test_full_speed(full_cat):
    full_cat.search_lines("warm up")
    worst = 0.0
    for q, _ in CASES:
        t = time.perf_counter()
        full_cat.search_lines(q)
        worst = max(worst, time.perf_counter() - t)
    t = time.perf_counter()
    full_cat.pick_offer("kaspersky/kaspersky-endpoint-security-для-бизнеса-стандартный", quantity=50,
                        license_kind="new", term_months=12, org_type="commercial")
    worst = max(worst, time.perf_counter() - t)
    assert worst < 0.150, worst
