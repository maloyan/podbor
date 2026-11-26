"""Retention: delete dialogs older than N days with their messages, steps, КП rows and files, and requisites.

Run: `python -m app.api.purge` (N from DIALOG_RETENTION_DAYS, default 0 = keep everything) or
`python -m app.api.purge --days 30`. The dialog database is DIALOGS_PATH (default var/dialogs.sqlite).
Age = the time of the last activity of the dialog (`updated`).
"""
from __future__ import annotations

import argparse
import logging
import os
import time
from pathlib import Path
from typing import Any

log = logging.getLogger("podbor.purge")
DAY = 86400


def retention_days() -> int:
    return int(os.getenv("DIALOG_RETENTION_DAYS", "0") or 0)


def _tables(store: Any) -> set[str]:
    with store.lock:
        return {r[0] for r in store.db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}


def purge(store: Any, days: int | None = None, now: float | None = None) -> dict:
    """Delete everything of the dialogs with no activity for `days` days. Returns counts. days <= 0: keep all."""
    days = retention_days() if days is None else int(days)
    out = {"dialogs": 0, "kp_files": 0, "days": days}
    if days <= 0:
        return out
    cutoff = (now or time.time()) - days * DAY
    with store.lock:
        ids = [r[0] for r in store.db.execute("SELECT id FROM dialogs WHERE COALESCE(updated, created, 0) < ?",
                                              (cutoff,)).fetchall()]
    if not ids:
        return out
    tables = _tables(store)
    marks = ",".join("?" * len(ids))
    files: list[str] = []
    with store.lock:
        kp_ids = [r[0] for r in store.db.execute(f"SELECT id FROM kps WHERE dialog_id IN ({marks})", ids)]
        files += [r[0] for r in store.db.execute(f"SELECT path FROM kps WHERE dialog_id IN ({marks})", ids) if r[0]]
        if "kp_rebuilt" in tables and kp_ids:
            km = ",".join("?" * len(kp_ids))
            files += [r[0] for r in store.db.execute(f"SELECT path FROM kp_rebuilt WHERE kp_id IN ({km})", kp_ids)
                      if r[0]]
            store.db.execute(f"DELETE FROM kp_rebuilt WHERE kp_id IN ({km})", kp_ids)
        for table in ("messages", "steps", "kps", "unanswered", "kp_customer"):
            if table in tables:
                store.db.execute(f"DELETE FROM {table} WHERE dialog_id IN ({marks})", ids)
        store.db.execute(f"DELETE FROM dialogs WHERE id IN ({marks})", ids)
        store.db.commit()
    for f in dict.fromkeys(files):
        try:
            Path(f).unlink()
            out["kp_files"] += 1
        except OSError:
            pass
    out["dialogs"] = len(ids)
    log.info("retention: deleted %d dialogs and %d КП files older than %d days", len(ids), out["kp_files"], days)
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description="Delete dialogs, КП files and requisites older than N days.")
    ap.add_argument("--days", type=int, default=None, help="age in days (default: DIALOG_RETENTION_DAYS, 0 = keep)")
    ap.add_argument("--db", default=os.getenv("DIALOGS_PATH", "var/dialogs.sqlite"), help="dialog database")
    args = ap.parse_args()
    from app.agent.memory import DialogStore  # noqa: PLC0415
    print(purge(DialogStore(args.db), args.days))


if __name__ == "__main__":
    main()
