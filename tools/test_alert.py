"""Tests for tools/alert.py against a fake /healthz server (standard library HTTP server in a thread).

Run: uv run pytest tools/test_alert.py -q
"""
from __future__ import annotations

import json
import os
import socket
import sqlite3
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import alert  # noqa: E402


class FakeHealth:
    """A tiny server: GET /healthz answers with `status` and `body` (a dict or raw bytes)."""

    def __init__(self):
        self.status, self.body = 200, {"ok": True, "model": "m"}
        fake = self

        class H(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                raw = fake.body if isinstance(fake.body, bytes) else json.dumps(fake.body).encode()
                self.send_response(fake.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *a):
                pass

        self.srv = HTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_port}/healthz"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


@pytest.fixture()
def fake():
    f = FakeHealth()
    yield f
    f.close()


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def test_ok(fake, capsys):
    assert alert.check(fake.url) is None
    assert alert.main(["--url", fake.url]) == 0
    assert capsys.readouterr().out == ""
    assert alert.main(["--url", fake.url, "--ok"]) == 0
    assert "OK " in capsys.readouterr().out


def test_down_no_server(capsys):
    url = f"http://127.0.0.1:{_free_port()}/healthz"
    assert alert.check(url, timeout=2).startswith("DOWN")
    assert alert.main(["--url", url, "--timeout", "2"]) == 1
    out = capsys.readouterr().out
    assert out.count("\n") == 1 and "DOWN" in out


@pytest.mark.parametrize("status,body", [(500, {"ok": True}), (200, b"not json"), (200, {"ok": False})])
def test_down_bad_answer(fake, status, body):
    fake.status, fake.body = status, body
    assert alert.check(fake.url).startswith("DOWN")


def test_provider_down(fake):
    fake.body = {"ok": True, "llm_chain": {"providers": [{"name": "openrouter", "down": True, "down_for_s": 80.0},
                                                         {"name": "gigachat", "down": False, "down_for_s": 0}],
                                           "down": ["openrouter"], "ttl_s": 120}}
    line = alert.check(fake.url)
    assert line.startswith("PROVIDER DOWN") and "openrouter" in line and "1 of 2" in line


def test_all_providers_down(fake):
    fake.body = {"ok": True, "llm_chain": {"providers": [{"name": "openrouter", "down": True, "down_for_s": 5},
                                                         {"name": "gigachat", "down": True, "down_for_s": 9}],
                                           "down": ["openrouter", "gigachat"]}}
    assert "ALL providers" in alert.check(fake.url)


def test_chain_with_no_down_is_ok(fake):
    fake.body = {"ok": True, "llm_chain": {"providers": [{"name": "openrouter", "down": False}], "down": []}}
    assert alert.check(fake.url) is None


def _catalog(tmp_path: Path, refreshed_at: str | None) -> Path:
    db = tmp_path / "catalog.sqlite"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT)")
    if refreshed_at:
        con.execute("INSERT INTO meta VALUES('refreshed_at', ?)", (refreshed_at,))
    con.commit()
    con.close()
    return db


def test_feed_age_from_catalog_meta(fake, tmp_path):
    db = _catalog(tmp_path, "2026-11-25T04:30:00+0300")
    now = alert.parse_time("2026-11-26T10:30:00+0300")
    assert alert.check(fake.url, catalog=db, max_feed_age_h=36, now=now) is None
    line = alert.check(fake.url, catalog=db, max_feed_age_h=24, now=now)
    assert line.startswith("FEED OLD") and "30.0 h" in line and "meta.refreshed_at" in line


def test_feed_age_from_file_time(fake, tmp_path):
    db = _catalog(tmp_path, None)
    old = time.time() - 50 * 3600
    os.utime(db, (old, old))
    line = alert.check(fake.url, catalog=db, max_feed_age_h=48)
    assert line.startswith("FEED OLD") and "file time" in line


def test_feed_age_from_healthz_field(fake, tmp_path):
    now = time.time()
    fake.body = {"ok": True, "catalog": {"refreshed_at": now - 2 * 3600}}
    assert alert.check(fake.url, max_feed_age_h=1, now=now).startswith("FEED OLD")
    assert alert.check(fake.url, max_feed_age_h=3, now=now) is None


def test_feed_age_unknown(fake):
    assert "age unknown" in alert.check(fake.url, max_feed_age_h=24)


def test_feed_check_off_by_default(fake, tmp_path):
    db = _catalog(tmp_path, "2020-01-01T00:00:00+0000")
    assert alert.check(fake.url, catalog=db) is None


def test_bad_args():
    with pytest.raises(SystemExit) as e:
        alert.main(["--url", "http://x/healthz", "--max-feed-age-h", "0"])
    assert e.value.code == 2
