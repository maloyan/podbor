"""compare_with_feed: does the live page agree with the feed price?"""
from __future__ import annotations

from decimal import Decimal

from app.pages.models import ProductPage

TOLERANCE = Decimal("0.01")  # 1 %


def compare_with_feed(page: ProductPage, feed_price: Decimal | None) -> dict:
    """Return {agree, status, page_price, feed_price, diff_pct}.

    status:
      match               page price within 1 % of the feed price
      drift               both priced, difference above 1 %
      request_price_ok    page says «Запросить цену» and the feed price is 0 or missing
      request_price_only_page  page says «Запросить цену», feed has a price
      priced_only_page    page has a price, feed price is 0 or missing
      no_price            neither shows a price (and the page has no «Запросить цену»)
    """
    fp = Decimal(str(feed_price)) if feed_price is not None else None
    feed_zero = fp is None or fp == 0
    pp = page.price
    out = {"page_price": str(pp) if pp is not None else None,
           "feed_price": str(fp) if fp is not None else None, "diff_pct": None}
    if page.request_price:
        status = "request_price_ok" if feed_zero else "request_price_only_page"
    elif pp is None:
        status = "no_price"
    elif feed_zero:
        status = "priced_only_page"
    else:
        diff = (pp - fp) / fp
        out["diff_pct"] = float(round(diff * 100, 2))
        status = "match" if abs(diff) <= TOLERANCE else "drift"
    out["status"] = status
    out["agree"] = status in ("match", "request_price_ok")
    return out
