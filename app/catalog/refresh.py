"""Refresh the catalog from the live YML feed.

Usage: python -m app.catalog.refresh [--url URL] [--out var/catalog.sqlite]

Steps: download to a temp file, gunzip when the bytes are gzip, ingest into a temp database,
run sanity checks, keep the old database as catalog.prev.sqlite, rename the new one into place.
On any failed check the old catalog stays and the exit code is 1.
The running app reopens the file by itself (app/api/catalog_reload.py).

Cron (once a day at 04:30, inside the Docker stand):
  30 4 * * * cd /path/to/podbor && docker compose exec -T app python -m app.catalog.refresh >> var/logs/refresh.cron.log 2>&1
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

import httpx

from .ingest import FTS, SCHEMA, ingest

# Feed named by the organizer in the task chat on 2026-11-26. The older Softline.yml.gz also answers 200.
DEFAULT_URL = "https://store.softline.ru/feeds/Mindbox.yml.gz"
ALT_URL = "https://store.softline.ru/feeds/Softline.yml.gz"
USER_AGENT = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/131.0 Safari/537.36")
MAX_BYTES = 3 * 1024**3      # hard cap on the download and on the unpacked XML
MIN_BYTES = 1024             # anything smaller is an error page, not a feed
GZIP_MAGIC = b"\x1f\x8b"


class RefreshError(Exception):
    pass


def download(url: str, dest: Path, timeout: float = 300.0, max_bytes: int = MAX_BYTES) -> int:
    """Stream the URL into dest. Return the byte count."""
    n = 0
    with httpx.stream("GET", url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"},
                      timeout=httpx.Timeout(timeout, connect=30.0), follow_redirects=True) as r:
        if r.status_code != 200:
            raise RefreshError(f"HTTP {r.status_code} for {url}")
        declared = r.headers.get("content-length")
        if declared and int(declared) > max_bytes:
            raise RefreshError(f"feed too big: {declared} bytes")
        with open(dest, "wb") as f:
            for chunk in r.iter_bytes(1 << 20):
                n += len(chunk)
                if n > max_bytes:
                    raise RefreshError(f"feed too big: over {max_bytes} bytes")
                f.write(chunk)
    if declared and r.headers.get("content-encoding") in (None, "identity") and int(declared) != n:
        raise RefreshError(f"short download: {n} of {declared} bytes")
    if n < MIN_BYTES:
        raise RefreshError(f"feed too small: {n} bytes")
    return n


def to_xml(raw: Path, xml: Path, max_bytes: int = MAX_BYTES) -> bool:
    """Gunzip raw into xml when it starts with the gzip magic, else rename. Return True if it was gzip."""
    with open(raw, "rb") as f:
        is_gz = f.read(2) == GZIP_MAGIC
    if not is_gz:
        os.replace(raw, xml)
        return False
    n = 0
    with gzip.open(raw, "rb") as src, open(xml, "wb") as dst:
        while chunk := src.read(1 << 20):
            n += len(chunk)
            if n > max_bytes:
                raise RefreshError("unpacked feed too big")
            dst.write(chunk)
    raw.unlink()
    return True


def feed_date(xml: Path) -> str | None:
    with open(xml, "rb") as f:
        head = f.read(4096).decode("utf-8", "replace")
    if "<yml_catalog" not in head:
        raise RefreshError("not a YML feed: no <yml_catalog> in the first 4 KB")
    m = re.search(r'<yml_catalog[^>]*\bdate="([^"]+)"', head)
    return m.group(1) if m else None


def _schema(con: sqlite3.Connection) -> dict[str, list[str]]:
    tables = [r[0] for r in con.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'lines_fts_%' ORDER BY name")]
    return {t: [r[1] for r in con.execute(f"PRAGMA table_info({t})")] for t in tables}


def expected_schema() -> dict[str, list[str]]:
    con = sqlite3.connect(":memory:")
    con.executescript(SCHEMA + FTS)
    out = _schema(con)
    con.close()
    return out


def counts(db: Path) -> dict:
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        return {"offers": con.execute("SELECT count(*) FROM offers").fetchone()[0],
                "priced": con.execute("SELECT count(*) FROM offers WHERE price IS NOT NULL").fetchone()[0],
                "available": con.execute("SELECT count(*) FROM offers WHERE available=1").fetchone()[0],
                "lines": con.execute("SELECT count(*) FROM lines").fetchone()[0]}
    finally:
        con.close()


def check(new_db: Path, old_db: Path | None, min_offers: int, min_priced: int, max_change: float) -> dict:
    con = sqlite3.connect(f"file:{new_db}?mode=ro", uri=True)
    try:
        got = _schema(con)
    finally:
        con.close()
    if got != expected_schema():
        raise RefreshError("schema of the new database differs from app.catalog.ingest.SCHEMA")
    c = counts(new_db)
    if c["offers"] < min_offers:
        raise RefreshError(f"too few offers: {c['offers']} < {min_offers}")
    if c["priced"] < min_priced:
        raise RefreshError(f"too few priced offers: {c['priced']} < {min_priced}")
    if old_db and old_db.exists():
        try:
            prev = counts(old_db)["offers"]
        except sqlite3.Error:
            prev = 0
        c["prev_offers"] = prev
        if prev and abs(c["offers"] - prev) / prev > max_change:
            raise RefreshError(f"offer count moved too much: {prev} -> {c['offers']} (limit ±{max_change:.0%})")
    return c


def install(new_db: Path, out: Path) -> None:
    """Keep the current file as <stem>.prev.sqlite (hard link), then atomically rename new_db onto out."""
    if out.exists():
        prev = out.with_name(out.stem + ".prev" + out.suffix)
        if prev.exists():
            prev.unlink()
        try:
            os.link(out, prev)
        except OSError:
            shutil.copy2(out, prev)
    os.replace(new_db, out)


def log_line(out: Path, rec: dict) -> None:
    logs = out.parent / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    with open(logs / "refresh.log", "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def refresh(url: str = DEFAULT_URL, out: str | Path = "var/catalog.sqlite", *, min_offers: int = 50_000,
            min_priced: int = 20_000, max_change: float = 0.30, timeout: float = 300.0) -> dict:
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    rec: dict = {"time": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "url": url, "out": str(out)}
    work = Path(tempfile.mkdtemp(prefix=".refresh-", dir=out.parent))  # same file system as out
    try:
        raw, xml, new_db = work / "feed.raw", work / "feed.xml", work / "catalog.sqlite"
        rec["download_bytes"] = download(url, raw, timeout=timeout)
        rec["download_s"] = round(time.time() - t0, 1)
        rec["gzip"] = to_xml(raw, xml)
        rec["xml_bytes"] = xml.stat().st_size
        rec["feed_date"] = feed_date(xml)
        ingest(str(xml), str(new_db), verbose=False)
        con = sqlite3.connect(new_db)
        con.executemany("INSERT OR REPLACE INTO meta VALUES(?, ?)",
                        [("feed_date", rec["feed_date"] or ""), ("source_url", url), ("refreshed_at", rec["time"])])
        con.commit()
        con.close()
        rec.update(check(new_db, out, min_offers, min_priced, max_change))
        install(new_db, out)
        rec["ok"] = True
    except Exception as e:  # noqa: BLE001  any failure keeps the old catalog
        rec["ok"] = False
        rec["error"] = f"{type(e).__name__}: {e}"
    finally:
        shutil.rmtree(work, ignore_errors=True)
        rec["seconds"] = round(time.time() - t0, 1)
        log_line(out, rec)
    return rec


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--url", default=os.getenv("FEED_URL", DEFAULT_URL))
    ap.add_argument("--out", default=os.getenv("CATALOG_PATH", "var/catalog.sqlite"))
    ap.add_argument("--min-offers", type=int, default=50_000)
    ap.add_argument("--min-priced", type=int, default=20_000)
    ap.add_argument("--max-change", type=float, default=0.30)
    ap.add_argument("--timeout", type=float, default=300.0)
    a = ap.parse_args(argv)
    rec = refresh(a.url, a.out, min_offers=a.min_offers, min_priced=a.min_priced,
                  max_change=a.max_change, timeout=a.timeout)
    print(json.dumps(rec, ensure_ascii=False, indent=1))
    return 0 if rec["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
