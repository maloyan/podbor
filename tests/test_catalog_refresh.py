"""Feed refresh: local HTTP server, tiny feed, no real network."""
from __future__ import annotations

import gzip
import http.server
import json
import sqlite3
import threading
from pathlib import Path

import pytest

from app.api.catalog_reload import ReloadingCatalog
from app.catalog import refresh as R

FEED = Path(__file__).parent / "fixtures" / "feed_small.xml"


@pytest.fixture()
def server(tmp_path):
    root = tmp_path / "www"
    root.mkdir()
    raw = FEED.read_bytes()
    (root / "plain.yml.gz").write_bytes(raw)           # plain XML with a .gz name, like the hackathon file
    (root / "real.yml.gz").write_bytes(gzip.compress(raw))
    (root / "tiny.xml").write_bytes(b'<?xml version="1.0"?><yml_catalog date="2026-11-26 10:00"><shop>'
                                    b"<categories/><offers/></shop></yml_catalog>" + b" " * 2000)

    class H(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **k):
            super().__init__(*a, directory=str(root), **k)

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def _n(db: Path) -> int:
    con = sqlite3.connect(db)
    try:
        return con.execute("SELECT count(*) FROM offers").fetchone()[0]
    finally:
        con.close()


LOW = dict(min_offers=1, min_priced=0)


@pytest.mark.parametrize("name,is_gz", [("plain.yml.gz", False), ("real.yml.gz", True)])
def test_refresh_success_plain_and_gzip(server, tmp_path, name, is_gz):
    out = tmp_path / "var" / "catalog.sqlite"
    rec = R.refresh(f"{server}/{name}", out, **LOW)
    assert rec["ok"], rec
    assert rec["gzip"] is is_gz
    assert rec["offers"] == _n(out) > 0
    assert rec["feed_date"]
    con = sqlite3.connect(out)
    meta = dict(con.execute("SELECT key, value FROM meta"))
    con.close()
    assert meta["source_url"].endswith(name)
    log = (tmp_path / "var" / "logs" / "refresh.log").read_text().strip().splitlines()
    assert json.loads(log[-1])["ok"] is True
    assert not list(out.parent.glob(".refresh-*"))  # temp dir cleaned


def test_second_refresh_keeps_prev(server, tmp_path):
    out = tmp_path / "catalog.sqlite"
    assert R.refresh(f"{server}/plain.yml.gz", out, **LOW)["ok"]
    rec = R.refresh(f"{server}/real.yml.gz", out, **LOW)
    assert rec["ok"] and rec["prev_offers"] == rec["offers"]
    assert (tmp_path / "catalog.prev.sqlite").exists()


def test_too_small_feed_rejected_old_db_stays(server, tmp_path):
    out = tmp_path / "catalog.sqlite"
    assert R.refresh(f"{server}/plain.yml.gz", out, **LOW)["ok"]
    before, ino = _n(out), out.stat().st_ino
    rec = R.refresh(f"{server}/tiny.xml", out, min_offers=50_000, min_priced=20_000)
    assert not rec["ok"] and "too few offers" in rec["error"]
    assert out.stat().st_ino == ino and _n(out) == before
    assert R.main(["--url", f"{server}/tiny.xml", "--out", str(out)]) == 1


def test_count_jump_rejected(server, tmp_path):
    out = tmp_path / "catalog.sqlite"
    assert R.refresh(f"{server}/plain.yml.gz", out, **LOW)["ok"]
    rec = R.refresh(f"{server}/tiny.xml", out, min_offers=0, min_priced=0)
    assert not rec["ok"] and "moved too much" in rec["error"]


def test_http_error_and_missing_file(server, tmp_path):
    rec = R.refresh(f"{server}/nope.xml", tmp_path / "c.sqlite", **LOW)
    assert not rec["ok"] and "HTTP 404" in rec["error"]
    assert not (tmp_path / "c.sqlite").exists()


def test_reloading_catalog_reopens_after_swap(server, tmp_path):
    out = tmp_path / "catalog.sqlite"
    assert R.refresh(f"{server}/plain.yml.gz", out, **LOW)["ok"]
    opened = []

    class Fake:
        def __init__(self, path):
            opened.append(path)
            self.n = _n(Path(path))

    cat = ReloadingCatalog(str(out), Fake, check_seconds=0)
    cat.needs = lambda: "x"
    assert cat.n > 0 and cat.reloads == 0
    assert R.refresh(f"{server}/real.yml.gz", out, **LOW)["ok"]
    assert cat.n > 0 and cat.reloads == 1 and len(opened) == 2
    assert cat.needs() == "x"


def test_default_feed_url_is_the_one_the_organizer_named():
    # Task chat, 2026-11-26: the organizer named Mindbox.yml.gz; Softline.yml.gz also answers.
    assert R.DEFAULT_URL == "https://store.softline.ru/feeds/Mindbox.yml.gz"
    assert R.ALT_URL.endswith("/Softline.yml.gz")
