"""First-turn pass over ALL real requests (data/chats, 495 records): one message each, no follow-up.

    uv run python -m eval.first_turn --base-url http://localhost:8080 --concurrency 2 [--limit N] \
        [--state eval/runs/first_turn.jsonl] [--out eval/first_turn.md]

Resumable: records already in the state file are skipped. The report gives the share of first answers that
end in an offer card, a clarifying question, a knowledge-base answer, a hand-off, a refusal or an error,
plus the card fact check. «Closed with no manager» on the first turn = offer + kb + refusal + question
(the dialog continues without a person). The server rate limit (RATE_LIMIT_PER_MIN, default 10) bounds the speed.
The state file holds request text: it stays in eval/runs/ (gitignored).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

from eval.checks import REFUSAL_RE, check_card
from eval.client import ApiClient
from eval.feed import DEFAULT_FEED, build_index
from eval.tools.chat_records import first_message, load_records

OUTCOMES = ("offer", "question", "kb", "handoff", "refusal", "other", "error")


def classify(r: dict) -> str:
    a = r.get("answer")
    if r.get("error") or not a:
        return "error"
    if a.get("handoff"):
        return "handoff"
    if a.get("cards"):
        return "offer"
    if any(str(s.get("id", "")).startswith("kb:") for s in a.get("sources") or []):
        return "kb"
    if "?" in (a.get("text") or ""):
        return "question"
    if REFUSAL_RE.search(a.get("text") or ""):
        return "refusal"
    return "other"


def report(rows: list[dict], health: dict | None) -> tuple[dict, str]:
    n = len(rows)
    oc = Counter(r["outcome"] for r in rows)
    by_tag: dict[str, Counter] = defaultdict(Counter)
    for r in rows:
        by_tag[r["tag"]][r["outcome"]] += 1
    facts = Counter()
    for r in rows:
        facts.update(r.get("facts") or {})
    cost = [r.get("cost_rub") or 0 for r in rows if r["outcome"] != "error"]
    t = sorted(r["t_answer_ms"] / 1000 for r in rows if r.get("t_answer_ms"))
    closed = sum(oc[k] for k in ("offer", "kb", "question", "refusal"))
    s = {"date": datetime.now(timezone.utc).isoformat(timespec="seconds"), "model": (health or {}).get("model"),
         "n": n, "outcomes": {k: oc.get(k, 0) for k in OUTCOMES},
         "share": {k: round(oc.get(k, 0) / n, 3) if n else None for k in OUTCOMES},
         "closed_without_manager_first_turn": round(closed / n, 3) if n else None,
         "facts": dict(facts), "cost_rub_mean": round(sum(cost) / len(cost), 4) if cost else None,
         "answer_s_p50": t[len(t) // 2] if t else None, "answer_s_p90": t[int(len(t) * 0.9)] if t else None,
         "by_tag": {k: dict(v) for k, v in by_tag.items()}}
    L = ["# First-turn pass over the real requests", "", f"- Date: {s['date']}, model {s['model']}, records {n}",
         f"- Closed with no manager after turn 1 (offer + kb + question + refusal): "
         f"{(s['closed_without_manager_first_turn'] or 0) * 100:.1f} %",
         f"- Card facts: {s['facts']}", f"- Cost per first turn: {s['cost_rub_mean']} RUB; answer p50 {s['answer_s_p50']} s, p90 {s['answer_s_p90']} s",
         "", "| outcome | n | share |", "|---|---|---|"]
    L += [f"| {k} | {s['outcomes'][k]} | {(s['share'][k] or 0) * 100:.1f} % |" for k in OUTCOMES]
    L += ["", "| tag | " + " | ".join(OUTCOMES) + " |", "|---|" + "---|" * len(OUTCOMES)]
    L += [f"| {tag} | " + " | ".join(str(c.get(k, 0)) for k in OUTCOMES) + " |" for tag, c in sorted(by_tag.items())]
    return s, "\n".join(L) + "\n"


def spread(items: list, n: int) -> list:
    """n items evenly spaced over the list (the files are in order, so the sample covers every file)."""
    if n >= len(items):
        return list(items)
    step = len(items) / n
    return [items[int(i * step)] for i in range(n)]


async def main_async(a: argparse.Namespace) -> int:
    load_dotenv()
    recs = load_records()
    state = Path(a.state)
    state.parent.mkdir(parents=True, exist_ok=True)
    done: dict[str, dict] = {}
    if state.exists():
        for ln in state.read_text(encoding="utf-8").splitlines():
            try:
                d = json.loads(ln)
                if d.get("outcome") != "error" or not a.retry_errors:
                    done[d["record"]] = d
            except json.JSONDecodeError:
                continue
    todo = [r for r in recs if r.id not in done]
    if a.limit is not None:
        todo = spread(todo, a.limit) if a.spread else todo[: a.limit]
    feed = build_index(a.feed)
    api = ApiClient(a.base_url, manager_token=os.getenv("MANAGER_TOKEN"))
    health = await api.healthz()
    if health is None:
        print(f"server not reachable at {a.base_url}/healthz")
        await api.close()
        return 2
    sem = asyncio.Semaphore(a.concurrency)
    print(f"{len(done)} done, {len(todo)} to run")

    async def one(rec) -> None:
        async with sem:
            r = await api.turn(None, first_message(rec.text), rec.page_url or None)
        facts = Counter()
        for c in (r.get("answer") or {}).get("cards") or []:
            for f in check_card(c, feed):
                facts["stated"] += 1
                facts["invented" if f["invented"] else ("correct" if f["ok"] else "wrong")] += 1
        row = {"record": rec.id, "tag": rec.category, "outcome": classify(r), "facts": dict(facts),
               "dialog_id": r.get("dialog_id"), "t_answer_ms": r.get("t_answer_ms"), "error": r.get("error"),
               "cost_rub": ((r.get("done") or {}).get("usage") or {}).get("cost_rub"),
               "answer_text": ((r.get("answer") or {}).get("text") or "")[:300],
               "cards": [c.get("offer_id") for c in (r.get("answer") or {}).get("cards") or []]}
        done[rec.id] = row
        with open(state, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        print(f"{rec.id} {row['outcome']}", flush=True)

    t0 = time.monotonic()
    await asyncio.gather(*(one(r) for r in todo))
    await api.close()
    s, md = report(list(done.values()), health)
    s["elapsed_s"] = round(time.monotonic() - t0, 1)
    Path(a.out).write_text(md, encoding="utf-8")
    Path(a.out).with_suffix(".json").write_text(json.dumps(s, ensure_ascii=False, indent=1), encoding="utf-8")
    print(md)
    return 0


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base-url", default="http://localhost:8080")
    ap.add_argument("--concurrency", type=int, default=2)
    ap.add_argument("--limit", type=int)
    ap.add_argument("--spread", action="store_true",
                    help="with --limit: take the records evenly over all chat files, not the first N")
    ap.add_argument("--state", default="eval/runs/first_turn.jsonl")
    ap.add_argument("--out", default="eval/first_turn.md")
    ap.add_argument("--feed", default=str(DEFAULT_FEED))
    ap.add_argument("--retry-errors", action="store_true", help="run again the records that ended in an error")
    raise SystemExit(asyncio.run(main_async(ap.parse_args())))


if __name__ == "__main__":
    main()
