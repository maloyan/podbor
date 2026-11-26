import sqlite3
from pathlib import Path

import pytest

from app.catalog.ingest import ingest
from tests.fixtures.catalog_fixtures import small_db  # noqa: F401

FEED = Path(__file__).parent.parent / "data" / "feed.xml"


def test_fixture_ingest_counts(small_db):
    con = sqlite3.connect(small_db)
    n = con.execute("SELECT count(*) FROM offers").fetchone()[0]
    assert 300 <= n <= 2100  # wave 7 added MDaemon add-ons; wave 4 added the КриптоПро, Dr.Web, KES Cloud and Photoshop sets
    assert con.execute("SELECT count(*) FROM categories").fetchone()[0] > 9000
    assert con.execute("SELECT count(*) FROM lines").fetchone()[0] > 10
    # every offer has a line, and the line table agrees
    assert con.execute("SELECT count(*) FROM offers WHERE line_id NOT IN (SELECT line_id FROM lines)").fetchone()[0] == 0


def test_ingest_is_idempotent(tmp_path):
    db = tmp_path / "x.sqlite"
    feed = Path(__file__).parent / "fixtures" / "feed_small.xml"
    a = ingest(str(feed), str(db), verbose=False)
    b = ingest(str(feed), str(db), verbose=False)
    assert a["offers"] == b["offers"] and not (tmp_path / "x.sqlite.tmp").exists()


@pytest.mark.slow
def test_full_ingest(tmp_path):
    if not FEED.exists():
        pytest.skip("no feed")
    st = ingest(str(FEED), str(tmp_path / "full.sqlite"), verbose=False)
    assert st["offers"] == 136040
    assert st["priced"] == 55771
    assert st["available"] == 44601
    assert st["categories_with_offers"] == 335
    con = sqlite3.connect(tmp_path / "full.sqlite")
    assert con.execute("SELECT count(*) FROM offers WHERE name LIKE '%,'").fetchone()[0] == 12044
    assert con.execute("SELECT count(*) FROM offers WHERE vendor_code IS NULL").fetchone()[0] == 91062
    # big vendor lines are not one offer per line
    one = con.execute("SELECT sum(n_offers=1)*1.0/count(*) FROM lines WHERE vendor IN ('«Лаборатория Касперского»', 'Доктор Веб', 'Zoho Corporation Pvt. Ltd.')").fetchone()[0]
    assert one < 0.1
