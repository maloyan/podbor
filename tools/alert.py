"""Health alert for a running «Подбор» stand: one line and a non-zero exit code when something is wrong.

USAGE
    python3 tools/alert.py --url http://127.0.0.1:8791/healthz
    python3 tools/alert.py --url http://127.0.0.1:8791/healthz --catalog var/catalog.sqlite --max-feed-age-h 30
    python3 tools/alert.py --url ... --ok        # also print «OK ...» when all checks pass

Cron, every 5 minutes; the line goes to the cron mail or to any sender you pipe it to (docs/DEPLOY.md):
    */5 * * * * cd /path/to/podbor && python3 tools/alert.py --url http://127.0.0.1:8791/healthz \
        --catalog var/catalog.sqlite --max-feed-age-h 30 >> var/logs/alert.log 2>&1 || <your sender>

Checks, in this order (the first failed check is the line):
1. GET <url> answers HTTP 200 within --timeout seconds with JSON {"ok": true, ...}   -> «DOWN ...»
2. The provider chain (field `llm_chain` of /healthz, app/agent/failover.py) marks no provider down
                                                                                     -> «PROVIDER DOWN ...»
3. With --max-feed-age-h N: the catalog is not older than N hours                    -> «FEED OLD ...»
   Age source: a field of /healthz if the app reports one (`catalog.refreshed_at`, `refreshed_at`,
   `catalog.feed_date`, `feed_date`), else the `refreshed_at` row of the `meta` table in --catalog (written by
   `make refresh`), else the modification time of the --catalog file.

Exit codes: 0 = all checks pass, 1 = a check failed (one line on stdout), 2 = bad arguments.
Standard library only, so it runs on the host with the system python3, outside the container.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path


def fetch(url: str, timeout: float) -> tuple[dict | None, str | None]:
    """(health JSON, None) or (None, error text)."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:  # noqa: S310  (operator-given URL)
            if r.status != 200:
                return None, f"HTTP {r.status}"
            body = r.read()
    except urllib.error.HTTPError as e:
        return None, f"HTTP {e.code}"
    except (urllib.error.URLError, OSError, TimeoutError) as e:
        return None, f"{type(e).__name__}: {getattr(e, 'reason', e)}"
    try:
        data = json.loads(body)
    except ValueError:
        return None, "answer is not JSON"
    if not isinstance(data, dict) or data.get("ok") is not True:
        return None, "answer has no \"ok\": true"
    return data, None


def parse_time(v) -> float | None:
    """Epoch seconds from an epoch number or an ISO / feed date string («2026-11-25 10:00», «2026-11-25T10:00:00+0300»)."""
    if isinstance(v, (int, float)):
        return float(v)
    if not isinstance(v, str) or not v.strip():
        return None
    s = v.strip().replace("Z", "+00:00")
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%d %H:%M:%S%z", "%Y-%m-%dT%H:%M:%S",
                "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M%z", "%Y-%m-%d %H:%M%z"):
        try:
            d = datetime.strptime(s, fmt)
        except ValueError:
            continue
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return d.timestamp()
    try:
        return datetime.fromisoformat(s).timestamp()
    except ValueError:
        return None


def feed_time(health: dict, catalog: Path | None) -> tuple[float | None, str]:
    """(epoch of the catalog data, where it came from)."""
    cat = health.get("catalog") if isinstance(health.get("catalog"), dict) else {}
    for src, v in (("healthz catalog.refreshed_at", cat.get("refreshed_at")),
                   ("healthz refreshed_at", health.get("refreshed_at")),
                   ("healthz catalog.feed_date", cat.get("feed_date")),
                   ("healthz feed_date", health.get("feed_date"))):
        ts = parse_time(v)
        if ts is not None:
            return ts, src
    if catalog is None or not catalog.exists():
        return None, "no catalog file"
    try:
        con = sqlite3.connect(f"file:{catalog}?mode=ro", uri=True)
        try:
            row = con.execute("SELECT value FROM meta WHERE key='refreshed_at'").fetchone()
        finally:
            con.close()
    except sqlite3.Error:
        row = None
    ts = parse_time(row[0]) if row else None
    if ts is not None:
        return ts, f"{catalog} meta.refreshed_at"
    return catalog.stat().st_mtime, f"{catalog} file time"


def check(url: str, *, timeout: float = 10.0, catalog: Path | None = None, max_feed_age_h: float | None = None,
          now: float | None = None) -> str | None:
    """None when all checks pass, else the alert line."""
    health, err = fetch(url, timeout)
    if health is None:
        return f"DOWN {url}: {err}"
    chain = health.get("llm_chain") if isinstance(health.get("llm_chain"), dict) else {}
    down = [str(x) for x in chain.get("down") or []]
    if down:
        provs = {p.get("name"): p for p in chain.get("providers") or [] if isinstance(p, dict)}
        n_all = len(provs) or len(down)
        what = ", ".join(f"{d} ({provs.get(d, {}).get('down_for_s', '?')} s left)" for d in down)
        scope = "ALL providers" if len(down) >= n_all else f"{len(down)} of {n_all} providers"
        return f"PROVIDER DOWN {url}: {scope} marked down: {what}"
    if max_feed_age_h:
        ts, src = feed_time(health, catalog)
        if ts is None:
            return f"FEED OLD {url}: catalog age unknown ({src})"
        age_h = ((now if now is not None else time.time()) - ts) / 3600
        if age_h > max_feed_age_h:
            return f"FEED OLD {url}: catalog is {age_h:.1f} h old (limit {max_feed_age_h:g} h, {src})"
    return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", required=True, help="health URL, for example http://127.0.0.1:8791/healthz")
    ap.add_argument("--timeout", type=float, default=10.0, help="seconds to wait for /healthz (default 10)")
    ap.add_argument("--catalog", type=Path, help="var/catalog.sqlite of the stand, for the feed age")
    ap.add_argument("--max-feed-age-h", type=float,
                    help="alert when the catalog is older than this many hours (off when not given)")
    ap.add_argument("--ok", action="store_true", help="print «OK <url>» when all checks pass")
    a = ap.parse_args(argv)
    if a.max_feed_age_h is not None and a.max_feed_age_h <= 0:
        ap.error("--max-feed-age-h must be > 0")
    line = check(a.url, timeout=a.timeout, catalog=a.catalog, max_feed_age_h=a.max_feed_age_h)
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    if line:
        print(f"{stamp} {line}")
        return 1
    if a.ok:
        print(f"{stamp} OK {a.url}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
