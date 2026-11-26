"""Check every case expectation against data/feed.xml (streamed into the independent index).

    uv run python -m eval.tools.verify_cases [--out eval/cases/feed_check.json]

For each case: how many feed offers match the expected line filters (vendor_any, title_any, article_any,
exact_offer_any, category_any), how many of them have a price, whether `absent` patterns really have 0
offers, whether `forbid_card_title` words appear in matching offers, and whether a hand-off expectation
agrees with the prices. Exit code 1 when an expectation cannot be met by the feed.
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

from eval.cases_io import load_cases
from eval.checks import band_of, card_matches
from eval.feed import build_index

LINE_KEYS = ("vendor_any", "title_any", "article_any", "exact_offer_any", "category_any")


def verify(cases: list[dict], feed) -> list[dict]:
    out = []
    for c in cases:
        e = c.get("expect") or {}
        kinds = e.get("kind_any") or [e.get("kind")]
        row = {"id": c["id"], "kinds": kinds, "problems": [], "notes": []}
        if c.get("record") and not c.get("first"):
            row["problems"].append(c.get("load_error") or "record text not loaded")
        if any(e.get(k) for k in LINE_KEYS):
            flt = {k: e[k] for k in LINE_KEYS if e.get(k)}
            m = [o for o in feed.offers.values() if card_matches({"offer_id": o.id}, flt, feed)]
            pr = [o for o in m if o.priced]
            row.update(matches=len(m), priced=len(pr), sample=[f"{o.id} {o.price} {o.article}" for o in (pr or m)[:3]])
            if not m:
                row["problems"].append("no feed offer matches the expected line")
            offer_kinds = set(kinds) <= {"offer", "clarify_then_offer"}
            if offer_kinds and e.get("priced") and not pr:
                row["problems"].append("offer expected with a price, but no matching offer has a price")
            if e.get("must_handoff") and pr and set(kinds) == {"handoff"} and not re.search("скидк|discount", c.get("why", ""), re.I):
                row["notes"].append(f"must_handoff but {len(pr)} matching offers have a price (check the reason)")
            if e.get("quantity") and pr:
                q = int(e["quantity"])
                fit = [o for o in pr if (b := band_of(o)) is None or b[0] <= q <= b[1]]
                row["fit_quantity"] = len(fit)
                if not fit:
                    row["problems"].append(f"no priced matching offer allows quantity {q}")
            for w in e.get("forbid_card_title") or []:
                bad = [o.id for o in m if w.lower() in o.name.lower()]
                if bad:
                    row["problems"].append(f"forbid_card_title {w!r} appears in matching offers {bad[:3]}")
        if e.get("absent"):
            rx = re.compile(e["absent"], re.I)
            n = sum(1 for o in feed.offers.values() if rx.search(o.vendor + " " + o.name))
            row["absent_count"] = n
            if n:
                row["problems"].append(f"absent pattern {e['absent']!r} has {n} offers in the feed")
        for oid in e.get("exact_offer_any") or []:
            if not feed.get(str(oid)):
                row["problems"].append(f"exact offer {oid} not in feed")
        out.append(row)
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="eval/cases/feed_check.json")
    a = ap.parse_args()
    feed = build_index()
    rows = verify(load_cases("all"), feed)
    Path(a.out).write_text(json.dumps({"feed_offers": len(feed), "cases": rows}, ensure_ascii=False, indent=1), encoding="utf-8")
    bad = [r for r in rows if r["problems"]]
    for r in rows:
        flag = "BAD " if r["problems"] else ("NOTE" if r["notes"] else "ok  ")
        print(f"{flag} {r['id']:<24} matches={r.get('matches', '-')} priced={r.get('priced', '-')} "
              f"absent={r.get('absent_count', '-')} {r['problems'] or ''} {r['notes'] or ''}")
    print(f"\n{len(rows)} cases, {len(bad)} with problems -> {a.out}")
    raise SystemExit(1 if bad else 0)


if __name__ == "__main__":
    main()
