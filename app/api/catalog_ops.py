"""Catalog refresh that runs by itself, and the freshness the screens show.

- Scheduler: env FEED_REFRESH_EVERY_H (default 0 = off; the stand sets 24, the organizer said once a day is enough).
  A daemon thread of the app starts `python -m app.catalog.refresh` in a subprocess (download, ingest, checks,
  atomic swap, rollback), so a refresh never blocks requests. A file lock (var/catalog.refresh.lock) keeps two
  workers from running it at once. A failed refresh keeps the old catalog; the result is in the status.
- Status (GET /api/manager/catalog/status, and `catalog` in /healthz): catalog built at, feed date, offers, priced
  offers, last refresh result (prices changed, offers added / removed), next refresh time, running.
- «Обновить каталог сейчас»: POST /api/manager/catalog/refresh (manager token; 409 while one runs).
- The price time line under the cards: «Цены каталога на ДД.ММ.ГГГГ ЧЧ:ММ МСК» from the catalog meta.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from app.api import opsdb
from app.api.manager import require_token

log = logging.getLogger("podbor.catalog_ops")
router = APIRouter(prefix="/api/manager/catalog")
STATE = {"running": False, "started": None, "next": None, "thread": None, "last": None}
_mutex = threading.Lock()


def catalog_path() -> Path:
    return Path(os.getenv("CATALOG_PATH", "var/catalog.sqlite"))


def every_h() -> float:
    try:
        return max(0.0, float(os.getenv("FEED_REFRESH_EVERY_H", "0") or 0))
    except ValueError:
        return 0.0


def _state_file(out: Path) -> Path:
    """The last refresh record of THIS catalog file: a test refresh on a copy (CATALOG_PATH=var/x.sqlite) must not
    show up in the status of the server that reads var/catalog.sqlite (found 2026-11-27)."""
    name = "refresh_last.json" if out.stem == "catalog" else f"refresh_last_{out.stem}.json"
    return out.parent / "logs" / name


def _lock_file(out: Path) -> Path:
    return out.parent / ("catalog.refresh.lock" if out.stem == "catalog" else f"{out.stem}.refresh.lock")


def _meta(db: Path) -> dict:
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    except sqlite3.Error:
        return {}
    try:
        meta = {k: v for k, v in con.execute("SELECT key, value FROM meta").fetchall()}
        meta["_offers"] = con.execute("SELECT count(*) FROM offers").fetchone()[0]
        meta["_priced"] = con.execute("SELECT count(*) FROM offers WHERE price IS NOT NULL AND price_num > 0"
                                      ).fetchone()[0]
        return meta
    except sqlite3.Error:
        return {}
    finally:
        con.close()


def _fmt_feed_date(raw: str | None) -> str | None:
    """«2026-11-25 14:02» (the YML date, shop time = MSK) → «25.11.2026 14:02 МСК»."""
    if not raw:
        return None
    s = raw.strip().replace("T", " ")
    for part, fmt in ((s[:16], "%Y-%m-%d %H:%M"), (s[:10], "%Y-%m-%d")):
        try:
            return dt.datetime.strptime(part, fmt).strftime("%d.%m.%Y %H:%M") + " МСК"
        except ValueError:
            continue
    return None


def _feed_file_date() -> str | None:
    """The `<yml_catalog date>` of the feed file the catalog was built from (FEED_PATH, default data/feed.xml)."""
    import re  # noqa: PLC0415
    fp = Path(os.getenv("FEED_PATH", "data/feed.xml"))
    try:
        head = fp.open("rb").read(4096).decode("utf-8", "replace")
    except OSError:
        return None
    m = re.search(r'<yml_catalog[^>]*\bdate="([^"]+)"', head)
    return m.group(1) if m else None


def _feed_date(meta: dict) -> str | None:
    return _fmt_feed_date(meta.get("feed_date")) or _fmt_feed_date(_feed_file_date())


_PT_CACHE: dict = {"t": 0.0, "v": None, "sig": None}


def price_time() -> str | None:
    """«ДД.ММ.ГГГГ ЧЧ:ММ МСК» of the loaded catalog prices (feed date; else the build time of the file)."""
    p = catalog_path()
    try:
        sig = (p.stat().st_ino, p.stat().st_mtime_ns)
    except OSError:
        return None
    if _PT_CACHE["sig"] == sig and time.time() - _PT_CACHE["t"] < 60:
        return _PT_CACHE["v"]
    meta = _meta(p)
    v = _feed_date(meta) or (opsdb.msk_text(p.stat().st_mtime) + " МСК")
    _PT_CACHE.update(t=time.time(), v=v, sig=sig)
    return v


def _read_last(out: Path) -> dict | None:
    f = _state_file(out)
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write_last(out: Path, rec: dict) -> None:
    f = _state_file(out)
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, f)


def diff(prev: Path, new: Path) -> dict:
    """Offers added / removed and prices changed between two catalog files."""
    con = sqlite3.connect(f"file:{new}?mode=ro", uri=True)
    try:
        con.execute("ATTACH DATABASE ? AS old", (f"file:{prev}?mode=ro",))
        added = con.execute("SELECT count(*) FROM offers n WHERE NOT EXISTS (SELECT 1 FROM old.offers o "
                            "WHERE o.id=n.id)").fetchone()[0]
        removed = con.execute("SELECT count(*) FROM old.offers o WHERE NOT EXISTS (SELECT 1 FROM offers n "
                              "WHERE n.id=o.id)").fetchone()[0]
        changed = con.execute("SELECT count(*) FROM offers n JOIN old.offers o ON o.id=n.id "
                              "WHERE COALESCE(o.price, '') != COALESCE(n.price, '')").fetchone()[0]
        return {"added": added, "removed": removed, "price_changed": changed}
    finally:
        con.close()


def status() -> dict:
    out = catalog_path()
    meta = _meta(out) if out.exists() else {}
    built = None
    if out.exists():
        built = opsdb.msk_text(out.stat().st_mtime) + " МСК"
    last = STATE.get("last") or _read_last(out)
    nxt = STATE.get("next")
    return {"path": str(out), "exists": out.exists(), "built_at": built,
            "feed_date": _feed_date(meta) if meta else None, "refreshed_at": meta.get("refreshed_at"),
            "offers": meta.get("_offers"), "priced": meta.get("_priced"),
            "running": bool(STATE["running"]), "started": STATE["started"],
            "every_h": every_h(), "next_at": (opsdb.msk_text(nxt) + " МСК") if nxt else None, "next_ts": nxt,
            "last": last}


def _cmd(out: Path) -> list[str]:
    url = os.getenv("FEED_URL", "https://store.softline.ru/feeds/Mindbox.yml.gz")
    return [sys.executable, "-m", "app.catalog.refresh", "--url", url, "--out", str(out),
            "--min-offers", os.getenv("FEED_MIN_OFFERS", "50000"),
            "--min-priced", os.getenv("FEED_MIN_PRICED", "20000"),
            "--timeout", os.getenv("FEED_TIMEOUT_S", "300")]


def run_refresh(timeout: float | None = None) -> dict:
    """One refresh in a subprocess under the file lock. Returns the result record (never raises)."""
    import fcntl  # noqa: PLC0415  (POSIX: the stand and the dev machines)

    out = catalog_path()
    out.parent.mkdir(parents=True, exist_ok=True)
    lock = open(_lock_file(out), "a+")
    try:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return {"ok": False, "busy": True, "error": "обновление уже идёт"}
        with _mutex:
            STATE["running"], STATE["started"] = True, time.time()
        t0 = time.time()
        rec: dict = {"started": opsdb.msk_text(t0) + " МСК"}
        before = out.with_name(out.stem + ".prev" + out.suffix)
        try:
            proc = subprocess.run(_cmd(out), capture_output=True, text=True,
                                  timeout=timeout or float(os.getenv("FEED_REFRESH_TIMEOUT_S", "1800")),
                                  cwd=str(Path(__file__).resolve().parents[2]))
            try:
                got = json.loads(proc.stdout or "{}")
            except ValueError:
                got = {"ok": False, "error": (proc.stderr or "no output")[-300:]}
            rec.update({k: got.get(k) for k in ("ok", "error", "offers", "priced", "prev_offers", "feed_date",
                                                "download_bytes", "seconds")})
            rec["ok"] = bool(got.get("ok"))
            if rec["ok"] and before.exists():
                try:
                    rec.update(diff(before, out))
                except sqlite3.Error as e:
                    rec["diff_error"] = str(e)
        except subprocess.TimeoutExpired:
            rec.update(ok=False, error="обновление не уложилось во время")
        except Exception as e:  # noqa: BLE001  a refresh never breaks the app
            rec.update(ok=False, error=f"{type(e).__name__}: {e}")
        rec["finished"] = opsdb.msk_text(time.time()) + " МСК"
        rec["finished_ts"] = time.time()
        rec["kept_old"] = not rec["ok"]
        _write_last(out, rec)
        STATE["last"] = rec
        if not rec["ok"]:
            log.warning("catalog refresh failed, the old catalog stays: %s", rec.get("error"))
        return rec
    finally:
        with _mutex:
            STATE["running"] = False
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
        finally:
            lock.close()


def start_async() -> bool:
    """«Обновить каталог сейчас»: start one refresh in a thread. False when one runs already."""
    with _mutex:
        if STATE["running"]:
            return False
        STATE["running"], STATE["started"] = True, time.time()

    def go():
        with _mutex:
            STATE["running"] = False  # run_refresh takes the flag again under the file lock
        run_refresh()
    threading.Thread(target=go, name="catalog-refresh", daemon=True).start()
    return True


def tick(now: float | None = None) -> dict | None:
    """One scheduler step: run the refresh when it is due. Returns the record when it ran."""
    h = every_h()
    if h <= 0:
        STATE["next"] = None
        return None
    now = now or time.time()
    if STATE["next"] is None:
        last = _read_last(catalog_path()) or {}
        base = float(last.get("finished_ts") or 0)
        STATE["next"] = base + h * 3600 if base else now
    if now < STATE["next"]:
        return None
    rec = run_refresh()
    if rec.get("busy"):
        STATE["next"] = now + 600  # another worker runs it: look again in 10 minutes
        return rec
    STATE["next"] = time.time() + h * 3600
    return rec


def start_scheduler(poll_s: float = 60.0) -> bool:
    """Start the scheduler thread once per process (FEED_REFRESH_EVERY_H > 0)."""
    if every_h() <= 0 or (STATE["thread"] is not None and STATE["thread"].is_alive()):
        return False

    def loop():
        while every_h() > 0:
            try:
                tick()
            except Exception as e:  # noqa: BLE001
                log.warning("catalog scheduler tick failed: %s", e)
            time.sleep(poll_s)
    t = threading.Thread(target=loop, name="catalog-scheduler", daemon=True)
    STATE["thread"] = t
    t.start()
    return True


@router.get("/status", dependencies=[Depends(require_token)])
def get_status():
    return status()


@router.post("/refresh", dependencies=[Depends(require_token)])
def post_refresh():
    if STATE["running"] or not start_async():
        raise HTTPException(409, "обновление каталога уже идёт")
    return {"started": True, "status": status()}


def public_status() -> dict[str, Any]:
    s = status()
    last = s.get("last") or {}
    return {k: s.get(k) for k in ("built_at", "feed_date", "offers", "priced", "running", "every_h", "next_at")} | {
        "last_ok": last.get("ok"), "last_finished": last.get("finished"),
        "last_changes": {k: last.get(k) for k in ("price_changed", "added", "removed")} if last.get("ok") else None}
