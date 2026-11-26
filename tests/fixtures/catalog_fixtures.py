"""Shared pytest fixtures for catalog tests. Import them into a test module."""
import os
from pathlib import Path

import pytest

HERE = Path(__file__).parent
# CATALOG_TEST_DB: test a copy (var/catalog_w3.sqlite) while the live server reads var/catalog.sqlite.
FULL_DB = Path(os.getenv("CATALOG_TEST_DB") or HERE.parent.parent / "var" / "catalog.sqlite")


@pytest.fixture(scope="session")
def small_db(tmp_path_factory) -> str:
    from app.catalog.ingest import ingest

    db = tmp_path_factory.mktemp("cat") / "small.sqlite"
    ingest(str(HERE / "feed_small.xml"), str(db), verbose=False)
    return str(db)


@pytest.fixture(scope="session")
def cat(small_db):
    from app.catalog.store import Catalog

    return Catalog(small_db)


@pytest.fixture(scope="session")
def full_cat():
    from app.catalog.store import Catalog

    if not FULL_DB.exists():
        pytest.skip("run make ingest first")
    return Catalog(str(FULL_DB))


@pytest.fixture(scope="session")
def feed_vendors() -> set[str]:
    return set((HERE / "feed_vendors.txt").read_text(encoding="utf-8").splitlines())
