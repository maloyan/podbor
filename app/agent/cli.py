"""Terminal chat for debugging: prints each step, the answer, cards and usage.

Usage: uv run python -m app.agent.cli [--fakes] [--assist] ["first message"]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("message", nargs="*", help="first message; without it the chat is interactive")
    ap.add_argument("--fakes", action="store_true", help="use the in-memory fakes (USE_FAKES=1)")
    ap.add_argument("--assist", action="store_true", help="AGENT_MODE=assist")
    ap.add_argument("--dialog", default=None, help="continue a dialog id")
    ap.add_argument("--once", action="store_true", help="exit after the first message")
    args = ap.parse_args()
    if args.fakes:
        os.environ["USE_FAKES"] = "1"
    if args.assist:
        os.environ["AGENT_MODE"] = "assist"
    from app.api.deps import WIRING, build_agent  # noqa: PLC0415
    agent = build_agent()
    print(f"model={agent.llm.model} wiring={WIRING} mode={agent.mode}", file=sys.stderr)
    did = args.dialog
    first = " ".join(args.message).strip()
    while True:
        msg = first or input("\nклиент> ").strip()
        first = ""
        if not msg or msg in ("exit", "quit"):
            break
        async for ev in agent.run_turn(did, msg, None):
            d = ev.data
            if ev.type == "step":
                print(f"  [{d['n']}] {d['tool']} {json.dumps(d['args'], ensure_ascii=False)} -> "
                      f"{d['result_summary']} ({d['ms']} ms)")
            elif ev.type == "answer":
                print(f"\nагент> {d['text']}")
                for c in d["cards"]:
                    print(f"   карточка: {c['name']} | {c['article']} | {c['price_text']} {c['unit']} | "
                          f"кол-во {c.get('quantity')} | итого {c.get('total')} | {c['availability']}")
                for s in d["sources"]:
                    print(f"   источник: {s['title']} {s['url']}")
                if d["quick_replies"]:
                    print("   кнопки:", " | ".join(d["quick_replies"]))
                if d.get("kp_url"):
                    print("   КП:", d["kp_url"])
                if d["handoff"]:
                    print("   >> передано менеджеру")
            elif ev.type == "done":
                did = d["dialog_id"]
                print(f"   dialog={did} usage={d['usage']} {d['ms']} ms")
        if args.once:
            break


if __name__ == "__main__":
    asyncio.run(main())
