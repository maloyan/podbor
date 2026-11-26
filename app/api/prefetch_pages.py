"""Warm the product page cache (tool product_page) for the demo and the most asked products.

    uv run python -m app.api.prefetch_pages --from-eval --top-lines 200 [--from-fixtures] [--dry-run]

--from-eval      product pages of the eval cases (page_url) and the offers that the cases expect
--top-lines N    the N product pages that real clients asked from most often (data/chats page URLs)
--from-fixtures  copy the saved pages of tests/fixtures/pages into the cache, no network

The reader keeps 1 request per second and at most 2 requests per product (offer + family page). The cache is
PAGES_PATH (default var/pages.sqlite); a page younger than 24 h is not fetched again.
"""
from __future__ import annotations

import argparse
import asyncio
import gzip
import json
import os
import re
import time
from collections import Counter
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
FIX = ROOT / "tests" / "fixtures" / "pages"


def eval_urls(catalog_path: str) -> list[str]:
    urls, ids = [], []
    for f in sorted((ROOT / "eval" / "cases").glob("*.yaml")):
        for case in yaml.safe_load(f.read_text(encoding="utf-8")) or []:
            urls.append(case.get("page_url") or "")
            ids += [str(x) for x in (case.get("expect") or {}).get("exact_offer_any") or []]
    if ids and Path(catalog_path).exists():
        from app.catalog.store import Catalog  # noqa: PLC0415
        cat = Catalog(catalog_path)
        for oid in ids:
            off = cat.get_offer(oid)
            if off is not None and off.url:
                urls.append(off.url)
    return urls


def chat_urls(n: int) -> list[str]:
    from eval.tools.chat_records import load_records  # noqa: PLC0415
    c = Counter(r.page_url for r in load_records() if r.page_url)
    return [u for u, _ in c.most_common()][: n * 2]


def seed_fixtures(pages_path: str) -> int:
    import httpx  # noqa: PLC0415

    from app.pages import ProductPages  # noqa: PLC0415
    idx = json.loads((FIX / "index.json").read_text())

    def handler(req):
        f = idx.get(str(req.url).split("?")[0])
        if not f:
            return httpx.Response(404)
        return httpx.Response(200, content=gzip.decompress((FIX / f).read_bytes()),
                              headers={"content-type": "text/html; charset=utf-8"})

    pp = ProductPages(pages_path, transport=httpx.MockTransport(handler), min_interval_s=0)
    n = sum(1 for u, f in idx.items() if not f.startswith("family_") and pp.get(u, max_age_hours=10**6))
    pp.close()
    return n


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--from-eval", action="store_true")
    ap.add_argument("--top-lines", type=int, default=0)
    ap.add_argument("--from-fixtures", action="store_true")
    ap.add_argument("--dry-run", action="store_true", help="print the URLs, fetch nothing")
    ap.add_argument("--pages-path", default=os.getenv("PAGES_PATH", "var/pages.sqlite"))
    ap.add_argument("--catalog", default=os.getenv("CATALOG_PATH", "var/catalog.sqlite"))
    a = ap.parse_args()
    if a.from_fixtures:
        print(f"fixtures: {seed_fixtures(a.pages_path)} offer pages cached")
    from app.agent.pagetool import is_product_url  # noqa: PLC0415
    urls: list[str] = []
    if a.from_eval:
        urls += eval_urls(a.catalog)
    if a.top_lines:
        urls += [u for u in chat_urls(a.top_lines) if is_product_url(u)][: a.top_lines]
    urls = list(dict.fromkeys(u.split("?")[0] for u in urls if is_product_url(u)))
    print(f"{len(urls)} product pages to warm")
    if a.dry_run or not urls:
        print("\n".join(urls))
        return
    from app.pages import ProductPages  # noqa: PLC0415
    pp = ProductPages(a.pages_path, timeout_s=10.0, min_interval_s=1.0)
    ok = 0
    t0 = time.monotonic()
    for i, u in enumerate(urls, 1):
        try:
            page = pp.get(u)
        except Exception as e:  # noqa: BLE001  the reader should not raise; one bad page must not stop the warm-up
            print(f"{i}/{len(urls)} err  {u} {type(e).__name__}", flush=True)
            continue
        ok += page is not None
        print(f"{i}/{len(urls)} {'ok ' if page else 'miss'} {u}", flush=True)
    print(f"cached {ok} of {len(urls)} in {time.monotonic() - t0:.0f} s, {pp.requests_made} requests")
    pp.close()


if __name__ == "__main__":
    main()
