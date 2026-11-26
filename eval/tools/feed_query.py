"""Search the feed (through the independent index) to author and verify eval cases.

Usage:
  python -m eval.tools.feed_query "mdaemon" [--vendor X] [--not standard] [--priced] [--show 10]
  python -m eval.tools.feed_query --code KL4867RA --code "kl4500ra*"
  python -m eval.tools.feed_query --id 504
Pattern is a case-insensitive regex over `vendor + name`.
"""
from __future__ import annotations

import argparse
import fnmatch
import re
from collections import Counter

from eval.feed import build_index


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("pattern", nargs="?")
    ap.add_argument("--vendor")
    ap.add_argument("--not", dest="neg", action="append", default=[])
    ap.add_argument("--priced", action="store_true")
    ap.add_argument("--zero", action="store_true", help="only price 0")
    ap.add_argument("--show", type=int, default=8)
    ap.add_argument("--code", action="append", default=[])
    ap.add_argument("--id", action="append", default=[])
    ap.add_argument("--params", action="store_true")
    a = ap.parse_args()
    idx = build_index()
    rows = []
    if a.id:
        rows = [idx.get(i) for i in a.id if idx.get(i)]
    elif a.code:
        for c in a.code:
            pat = c.lower()
            rows += [o for o in idx.offers.values()
                     if o.vendor_code and fnmatch.fnmatch(o.vendor_code.lower(), pat)]
    else:
        rx = re.compile(a.pattern or ".", re.I)
        negs = [re.compile(n, re.I) for n in a.neg]
        for o in idx.offers.values():
            text = f"{o.vendor} {o.name}"
            if not rx.search(text):
                continue
            if a.vendor and a.vendor.lower() not in o.vendor.lower():
                continue
            if any(n.search(text) for n in negs):
                continue
            if a.priced and not o.priced:
                continue
            if a.zero and o.priced:
                continue
            rows.append(o)
    priced = [o for o in rows if o.priced]
    print(f"matches={len(rows)} priced={len(priced)} available={sum(o.available for o in rows)}")
    print("vendors:", Counter(o.vendor for o in rows).most_common(5))
    print("categories:", [(idx.category_path(c)[-70:], n) for c, n in
                          Counter(o.category_id for o in rows).most_common(4)])
    for o in (priced + [o for o in rows if not o.priced])[: a.show]:
        print(f"  {o.id} | {o.price} | {o.vendor_code or '-'} | avail={int(o.available)} | {o.name[:120]}")
        if a.params:
            print(f"      {o.params} | {o.sales_notes} | {o.url}")


if __name__ == "__main__":
    main()
