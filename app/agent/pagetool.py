"""Product page reader for the agent (tool `product_page`), on top of app/pages.

- `prefetch(url)` starts a background fetch and returns at once (the dialog start with a product page_url).
- `get(url)` waits at most PAGE_WAIT_S (default 5 s) for a page that is not in the cache. On a timeout it
  returns (None, True) and the fetch goes on into the cache, so the next question finds the page.
- Only store.softline.ru URLs (app.pages.is_allowed_url). The reader never raises.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
from typing import Any

from app.pages import is_allowed_url

log = logging.getLogger("podbor.pages")


def is_product_url(url: str | None) -> bool:
    """A store page with a product path (vendor/product), not the home page, the basket or a section."""
    if not url or not is_allowed_url(url):
        return False
    parts = [p for p in re.sub(r"https?://[^/]+", "", url.split("?")[0]).split("/") if p]
    return len(parts) >= 2 and parts[0] not in ("basket", "delivery_info", "search", "catalog", "personal")


class PageReader:
    def __init__(self, pages: Any, wait_s: float | None = None, max_age_hours: int = 24):
        self.pages = pages
        self.wait_s = wait_s if wait_s is not None else float(os.getenv("PAGE_WAIT_S", "5"))
        self.max_age_hours = max_age_hours
        self.tasks: dict[str, asyncio.Task] = {}

    def _task(self, url: str) -> asyncio.Task:
        t = self.tasks.get(url)
        if t is None or (t.done() and (t.cancelled() or t.exception() is not None or t.result() is None)):
            t = asyncio.get_running_loop().create_task(self.pages.aget(url, max_age_hours=self.max_age_hours))
            self.tasks[url] = t
            if len(self.tasks) > 500:  # keep the map small: drop finished tasks
                for k in [k for k, v in self.tasks.items() if v.done()][:250]:
                    self.tasks.pop(k, None)
        return t

    def prefetch(self, url: str | None) -> None:
        if not is_product_url(url):
            return
        try:
            self._task(url)
        except RuntimeError:  # no running loop
            pass

    async def get(self, url: str) -> tuple[Any, bool]:
        """(page or None, timed_out)."""
        if not is_allowed_url(url):
            return None, False
        task = self._task(url)
        try:
            page = await asyncio.wait_for(asyncio.shield(task), timeout=self.wait_s)
            return page, False
        except asyncio.TimeoutError:
            log.info("product page not ready in %.1f s: %s", self.wait_s, url)
            return None, True
        except Exception as e:  # noqa: BLE001  the reader never breaks the turn
            log.info("product page failed %s: %s", url, type(e).__name__)
            return None, False

    def reason(self, url: str) -> str | None:
        """Why the page of url is not there (app/pages unavailable_reason: refused_url, not_found, http_<n>,
        fetch_failed, no_page), for the log; None when unknown."""
        fn = getattr(self.pages, "unavailable_reason", None)
        try:
            return fn(url) if callable(fn) else None
        except Exception:  # noqa: BLE001  the reader never raises
            return None

    async def drain(self) -> None:
        if self.tasks:
            await asyncio.gather(*self.tasks.values(), return_exceptions=True)
