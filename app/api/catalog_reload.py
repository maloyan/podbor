"""A catalog that reopens its SQLite file after `python -m app.catalog.refresh` replaced it.

The refresh renames a new file onto CATALOG_PATH. Open connections keep reading the old inode,
so this wrapper checks the file's inode and mtime at most once per CHECK_SECONDS and builds a
new Catalog when they change. Calls in flight finish on the old object.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from typing import Any

log = logging.getLogger("podbor.catalog_reload")
CHECK_SECONDS = float(os.getenv("CATALOG_RELOAD_SECONDS", "60"))


def _sig(path: str) -> tuple[int, int] | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_ino, st.st_mtime_ns


class ReloadingCatalog:
    def __init__(self, path: str, factory: Any = None, check_seconds: float = CHECK_SECONDS):
        if factory is None:
            from app.catalog.store import Catalog  # noqa: PLC0415
            factory = Catalog
        self._path, self._factory, self._every = path, factory, check_seconds
        self._lock = threading.Lock()
        self._inner = factory(path)
        self._sig = _sig(path)
        self._next = time.monotonic() + check_seconds
        self.reloads = 0

    def _maybe_reload(self) -> None:
        now = time.monotonic()
        if now < self._next or not self._lock.acquire(blocking=False):
            return
        try:
            self._next = now + self._every
            sig = _sig(self._path)
            if sig is None or sig == self._sig:
                return
            try:
                fresh = self._factory(self._path)
            except Exception as e:  # noqa: BLE001  keep serving the old catalog
                log.warning("catalog reload failed, keep the old one: %s", e)
                return
            for k, v in self.__dict__.items():  # carry attributes set on the wrapper (for example needs)
                if not k.startswith("_") and k != "reloads" and not hasattr(fresh, k):
                    setattr(fresh, k, v)
            self._inner, self._sig = fresh, sig
            self.reloads += 1
            log.info("catalog reloaded from %s", self._path)
        finally:
            self._lock.release()

    def __getattr__(self, name: str) -> Any:
        # Called only for names not set on the wrapper itself.
        if name.startswith("_"):
            raise AttributeError(name)
        self._maybe_reload()
        return getattr(self._inner, name)
