"""Archive old dialogs of a stand: hidden from the manager queues and the live stats, kept in the store.

USAGE
    python -m app.api.archive_dialogs --before 2026-11-27T12:00 [--dry-run] [--path var/dialogs.sqlite]
    python -m app.api.archive_dialogs --list            # the archived dialog ids
    python -m app.api.archive_dialogs --undo --before …  # unarchive the dialogs of that range

A dialog is archived when its last update is before the time (ISO 8601; no zone = Moscow time, the stand's time).
The mark lives in its own table `dialog_archive` of the dialog database: no row of the agent store changes, so the
history, the КП files and the step log stay. Effect:
- GET /api/manager/queue, /dialogs, /review/queue, /problems: archived dialogs are not listed;
- GET /api/manager/stats: computed over the dialogs that are not archived (archived_dialogs = their count);
- GET /api/manager/export.csv: every dialog stays, with the column `archived` = 1 or 0.
Idempotent: a second run with the same time marks nothing new.
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import re
import sys
import time
import types
from typing import Any

SCHEMA = "CREATE TABLE IF NOT EXISTS dialog_archive (dialog_id TEXT PRIMARY KEY, archived_at REAL, before_ts REAL)"
MSK = dt.timezone(dt.timedelta(hours=3))
_NOT_ARCHIVED = {"dialogs": "id NOT IN (SELECT dialog_id FROM dialog_archive)",
                 "messages": "dialog_id NOT IN (SELECT dialog_id FROM dialog_archive)"}


def ensure(st: Any) -> None:
    if getattr(st, "_archive_ready", False):
        return
    with st.lock:
        st.db.execute(SCHEMA)
        st.db.commit()
    st._archive_ready = True


def archived(st: Any) -> set[str]:
    """Ids of the archived dialogs (empty for a store with no database, as the fakes of the tests)."""
    try:
        ensure(st)
        with st.lock:
            return {r[0] for r in st.db.execute("SELECT dialog_id FROM dialog_archive").fetchall()}
    except Exception:  # noqa: BLE001
        return set()


def visible(st: Any, rows: list[dict], key: str = "id") -> list[dict]:
    hidden = archived(st)
    return [r for r in rows if r.get(key) not in hidden] if hidden else rows


def parse_time(s: str) -> float:
    t = dt.datetime.fromisoformat(s.strip().replace("Z", "+00:00"))
    if t.tzinfo is None:
        t = t.replace(tzinfo=MSK)
    return t.timestamp()


def archive(st: Any, before_ts: float, dry_run: bool = False, undo: bool = False) -> list[str]:
    """Mark (or with undo: unmark) the dialogs whose last update is before before_ts. Returns their ids."""
    ensure(st)
    with st.lock:
        rows = st.db.execute("SELECT id FROM dialogs WHERE COALESCE(updated, created, 0) < ? ORDER BY updated",
                             (before_ts,)).fetchall()
        ids = [r[0] for r in rows]
        done = {r[0] for r in st.db.execute("SELECT dialog_id FROM dialog_archive").fetchall()}
        todo = [i for i in ids if (i in done) == undo]
        if not dry_run:
            if undo:
                st.db.executemany("DELETE FROM dialog_archive WHERE dialog_id=?", [(i,) for i in todo])
            else:
                now = time.time()
                st.db.executemany("INSERT OR IGNORE INTO dialog_archive(dialog_id, archived_at, before_ts) "
                                  "VALUES (?,?,?)", [(i, now, before_ts) for i in todo])
            st.db.commit()
    return todo


# ---------------------------------------------------------------- live stats over the dialogs not archived
def _live_sql(sql: str) -> str:
    def add(m: re.Match) -> str:
        cond = _NOT_ARCHIVED[m.group(1)]
        return f"FROM {m.group(1)} WHERE {cond} " + ("AND " if m.group(2) else "")
    return re.sub(r"\bFROM (dialogs|messages)\b\s*(WHERE\s+)?", add, sql)


class _LiveView:
    """Read-only view of a DialogStore for its stats(): every query on `dialogs` and `messages` skips the archived
    dialogs. Methods of the store class run with this view as `self`, so their inner queries are filtered too."""

    def __init__(self, st: Any):
        self._st = st

    def _rows(self, sql: str, params: tuple = ()) -> list[dict]:
        return self._st._rows(_live_sql(sql), params)

    def _rows_raw(self, sql: str, params: tuple = ()) -> list[tuple]:
        return self._st._rows_raw(_live_sql(sql), params)

    def __getattr__(self, name: str) -> Any:
        fn = getattr(type(self._st), name, None)
        if callable(fn) and not name.startswith("__"):
            return types.MethodType(fn, self)
        return getattr(self._st, name)


def live_stats(st: Any) -> dict:
    """st.stats() over the dialogs that are not archived, plus `archived_dialogs`."""
    hidden = archived(st)
    if not hidden:
        return st.stats()
    out = type(st).stats(_LiveView(st))
    out["archived_dialogs"] = len(hidden)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--before", help="ISO time; no zone = Moscow time")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--undo", action="store_true")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--path", default=os.getenv("DIALOGS_PATH", "var/dialogs.sqlite"))
    a = ap.parse_args(argv)
    from app.agent.memory import DialogStore  # noqa: PLC0415
    if not os.path.exists(a.path):
        print(f"{a.path}: no dialog database")
        return 2
    st = DialogStore(a.path)
    if a.list:
        print("\n".join(sorted(archived(st))))
        return 0
    if not a.before:
        ap.error("--before is required")
    ts = parse_time(a.before)
    ids = archive(st, ts, dry_run=a.dry_run, undo=a.undo)
    verb = "would " + ("unarchive" if a.undo else "archive") if a.dry_run else ("unarchived" if a.undo else "archived")
    print(f"{verb} {len(ids)} dialogs updated before {dt.datetime.fromtimestamp(ts, MSK):%Y-%m-%d %H:%M} МСК; "
          f"archived now: {len(archived(st))}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
