"""5-turn scripted check of a model on the in-memory fakes (real API calls, costs money).

Usage: uv run python -m app.agent.model_check qwen/qwen3.7-flash deepseek/deepseek-v4-flash
Prints one JSON line per model and per turn trace with --verbose.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
import time
from pathlib import Path

from app.agent.llm import LLMClient, to_rub
from app.agent.loop import Agent
from app.agent.memory import DialogStore
from app.agent.tools import TOOL_NAMES

TURNS = [
    "не знаю, что нужно, но хотим защитить почту и файлы на 50 сотрудников",
    "почта своя, на нашем сервере, рабочие места на Windows, бюджет средний",
    "а есть ли российский аналог?",
    "и ещё нужен MDaemon Standard",
    "да, подготовьте КП на первый вариант защиты, 50 штук",
]


class Recorder:
    """Wraps the LLM client and records per-call metrics."""

    def __init__(self, inner: LLMClient):
        self.inner, self.model, self.calls = inner, inner.model, []

    async def chat(self, messages, tools=None, **kw):
        t0 = time.monotonic()
        try:
            r = await self.inner.chat(messages, tools=tools, **kw)
        except Exception as e:
            self.calls.append({"ms": int((time.monotonic() - t0) * 1000), "error": str(e)[:200]})
            raise
        self.calls.append({"ms": r.ms, "tin": r.usage.tokens_in, "tout": r.usage.tokens_out,
                           "cost_rub": to_rub(r.usage.cost, r.usage.currency),
                           "tools": [(c.name, c.parse_error is None and c.name in TOOL_NAMES) for c in r.tool_calls],
                           "final": not r.tool_calls})
        return r


async def check(model: str, verbose: bool) -> dict:
    from tests.fakes import FakeCatalog, FakeKB, FakeKP  # noqa: PLC0415
    tmp = Path(tempfile.mkdtemp())
    rec = Recorder(LLMClient(model=model, retries=2, timeout=60))
    agent = Agent(llm=rec, catalog=FakeCatalog(), kb=FakeKB(), kp_builder=FakeKP(tmp / "kp"),
                  store=DialogStore(tmp / "d.sqlite"), log_dir=tmp / "logs")
    did, t0, turns = None, time.monotonic(), []
    first_ms = None
    for msg in TURNS:
        tt = time.monotonic()
        steps, answer = [], None
        async for ev in agent.run_turn(did, msg, None):
            if ev.type == "step" and ev.data["n"] > 0:
                steps.append(f"{ev.data['tool']}({json.dumps(ev.data['args'], ensure_ascii=False)[:80]}) -> {ev.data['result_summary'][:60]}")
            elif ev.type == "answer":
                answer = ev.data
                if first_ms is None:
                    first_ms = int((time.monotonic() - tt) * 1000)
            elif ev.type == "done":
                did = ev.data["dialog_id"]
        turns.append({"msg": msg, "steps": steps, "text": answer["text"], "cards": [c["offer_id"] for c in answer["cards"]],
                      "handoff": answer["handoff"], "kp": answer.get("kp_url"), "ms": int((time.monotonic() - tt) * 1000)})
        if verbose:
            print(json.dumps(turns[-1], ensure_ascii=False, indent=1), file=sys.stderr)
    tool_calls = [t for c in rec.calls for t in c.get("tools", [])]
    checker_fail = sum(1 for s in agent.store.steps(did) if s["tool"] == "checker")
    finals = sum(1 for c in rec.calls if c.get("final"))
    return {
        "model": model,
        "tool_calls": len(tool_calls), "valid_tool_calls": sum(1 for _, ok in tool_calls if ok),
        "final_answers": finals, "checker_fail": checker_fail,
        "safe_handoffs": sum(1 for t in turns if t["handoff"] and not t["cards"]),
        "two_variants": len(turns[1]["cards"]) >= 2 or len(turns[0]["cards"]) >= 2,
        "kp": bool(turns[-1]["kp"]),
        "errors": sum(1 for c in rec.calls if "error" in c),
        "first_call_ms": rec.calls[0]["ms"] if rec.calls else None,
        "first_answer_ms": first_ms,
        "p50_call_ms": sorted(c["ms"] for c in rec.calls)[len(rec.calls) // 2] if rec.calls else None,
        "total_s": round(time.monotonic() - t0, 1),
        "calls": len(rec.calls),
        "tokens_in": sum(c.get("tin", 0) for c in rec.calls), "tokens_out": sum(c.get("tout", 0) for c in rec.calls),
        "cost_rub": round(sum(c.get("cost_rub", 0) for c in rec.calls), 3),
        "turns": turns,
    }


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("models", nargs="+")
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--out", default=None, help="append JSON lines here")
    a = ap.parse_args()
    for m in a.models:
        try:
            res = await check(m, a.verbose)
        except Exception as e:
            res = {"model": m, "fatal": f"{type(e).__name__}: {e}"[:300]}
        line = json.dumps(res, ensure_ascii=False)
        print(json.dumps({k: v for k, v in res.items() if k != "turns"}, ensure_ascii=False))
        if a.out:
            with open(a.out, "a") as f:
                f.write(line + "\n")


if __name__ == "__main__":
    asyncio.run(main())
