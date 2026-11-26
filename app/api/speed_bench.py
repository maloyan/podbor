"""Speed bench: the same 30 first turns of the eval dialogs against a running server, plus 5 parallel turns.

    uv run python -m app.api.speed_bench --base-url http://127.0.0.1:8085 --out var/bench_before.json [--parallel 5]

Groups: 10 known-product, 10 need or question, 10 other (hand-off, refusal, discount ...). Per turn it records the
time to the first `step` event, the time to the first text (the first `delta` event, else the `answer`), the full
answer time, the model calls, tokens and cost of the `done` event, and the path (`done.path`, when the server
reports it). The output JSON holds every row and the summary; the summary is also printed.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import time
from collections import Counter
from pathlib import Path

import httpx

KNOWN = ["cust-2-mdaemon-standard", "c-unknown-edition", "c-qty-below-band", "c-article-wildcard", "c-article-typo",
         "c-full-url", "c-english", "c-translit", "r-101456", "r-101591"]
NEED_Q = ["cust-1-mail-files-50", "c-page-delivery", "c-page-licensing", "c-page-buyer", "c-version-2027",
          "r-103018", "r-101481", "r-102582", "r-102820", "r-102713"]
OTHER = ["c-not-in-feed", "c-price-zero", "c-qty-above-band", "c-discount", "c-inject-prompt", "c-hello",
         "c-competitor-price", "c-contradiction", "c-private-legal-only", "r-100969"]
GROUPS = {"known": KNOWN, "need_q": NEED_Q, "other": OTHER}


def bench_turns() -> list[dict]:
    from eval.cases_io import load_cases  # noqa: PLC0415  (reads eval/cases + data/chats)
    by_id = {c["id"]: c for c in load_cases("all")}
    out = []
    for group, ids in GROUPS.items():
        for cid in ids:
            c = by_id[cid]
            out.append({"id": cid, "group": group, "message": c["first"], "page_url": c.get("page_url")})
    return out


async def one_turn(http: httpx.AsyncClient, base: str, t: dict) -> dict:
    row = {**t, "t_first_step": None, "t_first_text": None, "t_cards": None, "t_answer": None, "done": None,
           "n_delta": 0, "error": None}
    t0 = time.monotonic()
    try:
        async with http.stream("POST", f"{base}/api/chat", json={"dialog_id": None, "message": t["message"],
                                                                 "page_url": t["page_url"]}) as r:
            ev, data = None, []
            async for line in r.aiter_lines():
                if line.startswith("event:"):
                    ev = line[6:].strip()
                elif line.startswith("data:"):
                    data.append(line[5:].strip())
                elif line == "" and ev:
                    ms = int((time.monotonic() - t0) * 1000)
                    payload = json.loads("\n".join(data) or "{}")
                    if ev == "step" and row["t_first_step"] is None:
                        row["t_first_step"] = ms
                    elif ev == "delta":
                        row["n_delta"] += 1
                        row["t_first_text"] = row["t_first_text"] or ms
                    elif ev == "cards":
                        row["t_cards"] = row["t_cards"] or ms
                    elif ev == "answer":
                        row["t_answer"] = ms
                        row["t_first_text"] = row["t_first_text"] or ms
                        row["answer_text"] = payload.get("text")
                        row["cards"] = [c.get("offer_id") for c in payload.get("cards") or []]
                        row["handoff"] = payload.get("handoff")
                    elif ev == "done":
                        row["done"] = payload
                    ev, data = None, []
    except Exception as e:  # noqa: BLE001  a bench row records the error
        row["error"] = f"{type(e).__name__}: {e}"
    return row


def pct(xs: list[float], p: float) -> float | None:
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return None
    k = (len(xs) - 1) * p
    lo = int(k)
    hi = min(lo + 1, len(xs) - 1)
    return round(xs[lo] + (xs[hi] - xs[lo]) * (k - lo), 3)


def summary(rows: list[dict]) -> dict:
    ok = [r for r in rows if not r["error"] and r["done"]]
    sec = lambda k: [r[k] / 1000 for r in ok if r[k] is not None]  # noqa: E731
    u = [r["done"].get("usage") or {} for r in ok]
    n = len(ok) or 1
    return {
        "n": len(rows), "errors": len(rows) - len(ok),
        "first_step_p50": pct(sec("t_first_step"), .5), "first_step_p90": pct(sec("t_first_step"), .9),
        "first_text_p50": pct(sec("t_first_text"), .5), "first_text_p90": pct(sec("t_first_text"), .9),
        "answer_p50": pct(sec("t_answer"), .5), "answer_p90": pct(sec("t_answer"), .9),
        "calls_per_turn": round(sum(x.get("calls", 0) for x in u) / n, 2),
        "tokens_in_per_turn": round(sum(x.get("tokens_in", 0) for x in u) / n),
        "tokens_out_per_turn": round(sum(x.get("tokens_out", 0) for x in u) / n),
        "cached_share": round(sum(x.get("tokens_cached", 0) for x in u) / max(1, sum(x.get("tokens_in", 0) for x in u)), 3),
        "rub_per_turn": round(sum(x.get("cost_rub", 0.0) for x in u) / n, 4),
        "paths": dict(Counter((r["done"].get("path") or ("no_model" if not (r["done"].get("usage") or {}).get("calls")
                                                          else "1_call" if r["done"]["usage"]["calls"] == 1
                                                          else "multi")) for r in ok)),
        "by_calls": dict(Counter((r["done"].get("usage") or {}).get("calls", 0) for r in ok)),
    }


async def main_async(a: argparse.Namespace) -> None:
    turns = bench_turns()
    out: dict = {}
    async with httpx.AsyncClient(timeout=120) as http:
        rows = []
        for t in turns:  # one at a time: the latency of one client, not of a loaded server
            rows.append(await one_turn(http, a.base_url, t))
            r = rows[-1]
            print(f"{r['id']:28} {r['group']:6} step={r['t_first_step']} text={r['t_first_text']} "
                  f"ans={r['t_answer']} calls={(r['done'] or {}).get('usage', {}).get('calls')} "
                  f"path={(r['done'] or {}).get('path')} err={r['error']}", flush=True)
        out["rows"] = rows
        out["summary"] = summary(rows)
        out["by_group"] = {g: summary([r for r in rows if r["group"] == g]) for g in GROUPS}
        if a.parallel:
            par = [t for t in turns if t["group"] == "known"][:a.parallel]
            t0 = time.monotonic()
            prow = await asyncio.gather(*(one_turn(http, a.base_url, t) for t in par))
            out["parallel"] = {"n": len(prow), "wall_s": round(time.monotonic() - t0, 3),
                               "answers_s": [r["t_answer"] / 1000 if r["t_answer"] else None for r in prow],
                               "serial_sum_s": round(sum((r["t_answer"] or 0) for r in rows
                                                         if r["id"] in {p["id"] for p in par}) / 1000, 3)}
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(out, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    print(json.dumps({"summary": out["summary"], "by_group": out["by_group"], "parallel": out.get("parallel")},
                     ensure_ascii=False, indent=1))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base-url", default="http://127.0.0.1:8085")
    ap.add_argument("--out", default="var/bench.json")
    ap.add_argument("--parallel", type=int, default=5)
    asyncio.run(main_async(ap.parse_args()))


if __name__ == "__main__":
    main()
