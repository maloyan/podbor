"""Independent feed index for the eval: read straight from the feed XML, never from the product DB.

The feed is 292 MB, so it is streamed with iterparse and each element is cleared after use.
The index is cached as gzip JSON in eval/cache/ and rebuilt when the feed size or mtime changes.
"""
from __future__ import annotations

import gzip
import json
import os
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Iterator

DEFAULT_FEED = Path("data/feed.xml")
CACHE_DIR = Path(__file__).parent / "cache"
KEEP_PARAMS = ("Тип лицензии", "Срок действия", "Пользователь", "К-во узлов", "К-во пользователей до",
               "Тип организации", "Версия", "Номер записи в реестре отечественного ПО")


@dataclass
class FeedOffer:
    id: str
    name: str
    vendor: str
    price: str            # decimal string as in the feed, "0.00" = цена по запросу
    vendor_code: str
    url: str
    available: bool
    category_id: str = ""
    sales_notes: str = ""
    params: dict[str, list[str]] = field(default_factory=dict)

    @property
    def price_dec(self) -> Decimal:
        try:
            return Decimal(self.price or "0")
        except InvalidOperation:
            return Decimal(0)

    @property
    def priced(self) -> bool:
        return self.price_dec > 0

    @property
    def article(self) -> str:
        """SPEC §2: article = vendorCode, else «ID Store <offer id>»."""
        return self.vendor_code or f"ID Store {self.id}"


def iter_offers(feed_path: str | Path) -> Iterator[tuple[str, object]]:
    """Yield ("category", (id, parent, name)) and ("offer", FeedOffer) while streaming."""
    ctx = ET.iterparse(str(feed_path), events=("end",))
    for _, el in ctx:
        tag = el.tag
        if tag == "category":
            yield "category", (el.get("id"), el.get("parentId"), (el.text or "").strip())
            el.clear()
        elif tag == "offer":
            params: dict[str, list[str]] = {}
            for p in el.findall("param"):
                n = p.get("name") or ""
                if n in KEEP_PARAMS:
                    params.setdefault(n, []).append((p.text or "").strip())
            off = FeedOffer(
                id=el.get("id") or "",
                name=(el.findtext("name") or "").strip(),
                vendor=(el.findtext("vendor") or "").strip(),
                price=(el.findtext("price") or "0").strip(),
                vendor_code=(el.findtext("vendorCode") or "").strip(),
                url=(el.findtext("url") or "").strip(),
                available=(el.get("available") or "").lower() == "true",
                category_id=(el.findtext("categoryId") or "").strip(),
                sales_notes=(el.findtext("sales_notes") or "").strip(),
                params=params,
            )
            el.clear()
            yield "offer", off


class FeedIndex:
    def __init__(self, offers: dict[str, FeedOffer], categories: dict[str, tuple[str | None, str]]):
        self.offers = offers
        self.categories = categories
        self.by_code: dict[str, list[str]] = {}
        for o in offers.values():
            if o.vendor_code:
                self.by_code.setdefault(o.vendor_code.lower(), []).append(o.id)
        self.url_to_id = {o.url.rstrip("/").lower(): o.id for o in offers.values() if o.url}

    def get(self, offer_id: str) -> FeedOffer | None:
        return self.offers.get(str(offer_id))

    def category_path(self, cid: str) -> str:
        parts, seen = [], set()
        while cid and cid in self.categories and cid not in seen:
            seen.add(cid)
            parent, name = self.categories[cid]
            parts.append(name)
            cid = parent or ""
        return " / ".join(reversed(parts))

    def __len__(self) -> int:
        return len(self.offers)


def _cache_path(feed_path: Path) -> Path:
    st = feed_path.stat()
    return CACHE_DIR / f"feed_index_{st.st_size}_{int(st.st_mtime)}.json.gz"


def build_index(feed_path: str | Path = DEFAULT_FEED, use_cache: bool = True) -> FeedIndex:
    feed_path = Path(feed_path)
    cache = _cache_path(feed_path)
    if use_cache and cache.exists():
        with gzip.open(cache, "rt", encoding="utf-8") as f:
            raw = json.load(f)
        offers = {k: FeedOffer(**v) for k, v in raw["offers"].items()}
        cats = {k: tuple(v) for k, v in raw["categories"].items()}
        return FeedIndex(offers, cats)  # type: ignore[arg-type]
    offers: dict[str, FeedOffer] = {}
    cats: dict[str, tuple[str | None, str]] = {}
    for kind, obj in iter_offers(feed_path):
        if kind == "offer":
            offers[obj.id] = obj  # type: ignore[union-attr]
        else:
            cid, parent, name = obj  # type: ignore[misc]
            cats[cid] = (parent, name)
    if use_cache:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = cache.with_suffix(".tmp")
        with gzip.open(tmp, "wt", encoding="utf-8") as f:
            json.dump({"offers": {k: asdict(v) for k, v in offers.items()},
                       "categories": {k: list(v) for k, v in cats.items()}}, f, ensure_ascii=False)
        os.replace(tmp, cache)
    return FeedIndex(offers, cats)


if __name__ == "__main__":
    import sys
    import time
    t = time.time()
    idx = build_index(sys.argv[1] if len(sys.argv) > 1 else DEFAULT_FEED)
    n_priced = sum(1 for o in idx.offers.values() if o.priced)
    n_code = sum(1 for o in idx.offers.values() if o.vendor_code)
    print(f"offers={len(idx)} priced={n_priced} with_vendorCode={n_code} categories={len(idx.categories)} "
          f"in {time.time() - t:.1f}s")
