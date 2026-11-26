"""Eval run: plays every case against the product HTTP API and checks the dialogs with code.

    uv run python -m eval.run --base-url http://localhost:8080 --suite all \
        --out eval/report.md --jsonl eval/runs/<ts>.jsonl --concurrency 2 [--limit N] [--case ID ...]

Case fields (eval/cases/*.yaml):
  id, suite, first | record (+first_chars) | first_file, page_url, persona{slot: value}, assumed[],
  script[{say, expect_source, expect_kp}], agree_kp, why,
  expect{kind | kind_any, vendor_any, title_any, article_any, exact_offer_any, category_any, priced, quantity,
         variants_min, cards_min, max_questions, must_handoff, kb_topic, forbid_card_title, absent, text_any,
         forbid_text, first_text_any, first_text_neg, kp, no_kp, pii_masked, pii_values}
The feed is read from data/feed.xml (independent of the product database).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

from eval.cases_io import load_cases
from eval.checks import check_dialog, parse_kp_total
from eval.client import ApiClient
from eval.feed import DEFAULT_FEED, FeedIndex, build_index
from eval.sim import ClientLLM, new_state, next_message

MAX_CLIENT_TURNS = 8


async def play(case: dict, api: ApiClient, feed: FeedIndex, llm: ClientLLM) -> dict:
    transcript: list[dict] = []
    dialog_id = None
    state = new_state()
    msg: str | None = case.get("first")
    meta: dict = {"rule": "first"}
    if not msg:
        return {"case": case, "transcript": [], "result": {
            "case_id": case["id"], "suite": case.get("suite"), "passed": False, "expected_kinds": [],
            "fail_reasons": [f"load: {case.get('load_error') or 'empty first message'}"], "facts": {
                "stated": 0, "correct": 0, "wrong": 0, "invented": 0}, "suspects": [], "checks": {},
            "observed": {}, "closed_without_manager": False}}
    for _ in range(MAX_CLIENT_TURNS):
        r = await api.turn(dialog_id, msg, case.get("page_url"))
        dialog_id = r.get("dialog_id") or dialog_id
        turn = {"client": msg, "client_rule": meta.get("rule"), "answer": r["answer"], "done": r["done"],
                "steps": r["steps"], "t_first_ms": r["t_first_ms"], "t_first_work_ms": r.get("t_first_work_ms"), "t_answer_ms": r["t_answer_ms"],
                "t_total_ms": r["t_total_ms"], "status": r["status"], "error": r["error"]}
        if meta.get("script_step") is not None:
            turn["script_step"] = meta["script_step"]
        transcript.append(turn)
        if r["error"] or not r["answer"]:
            break
        msg, meta = await next_message(case, state, r["answer"], llm)
        if not msg:
            transcript[-1]["stop"] = meta.get("rule")
            break
    extras: dict = {"kp": {}}
    if dialog_id:
        d = await api.dialog(dialog_id)
        if d:
            extras["status"] = (d.get("dialog") or {}).get("status")
        if (case.get("expect") or {}).get("pii_masked"):
            md = await api.manager_dialog(dialog_id)
            if md:
                extras["pii"] = {"masked": [m.get("masked") for m in md.get("messages", []) if m.get("role") == "user"]}
    for i, t in enumerate(transcript):
        url = (t.get("answer") or {}).get("kp_url")
        if url:
            code, body = await api.fetch(url)
            if code != 200:
                extras["kp"][i] = {"error": f"GET {url} -> {code}"}
                continue
            try:
                total, text = parse_kp_total(body)
                extras["kp"][i] = {"total": str(total) if total is not None else None, "text": text}
            except Exception as e:
                extras["kp"][i] = {"error": f"pypdf: {type(e).__name__}: {e}"}
    result = check_dialog(case, transcript, feed, extras)
    result["dialog_id"] = dialog_id
    result["dialog_status"] = extras.get("status")
    result["metrics"] = dialog_metrics(transcript)
    return {"case": {k: v for k, v in case.items() if k != "first"}, "first_len": len(case.get("first") or ""),
            "transcript": transcript, "result": result,
            "kp": {i: {k: v for k, v in x.items() if k != "text"} for i, x in extras["kp"].items()}}


def dialog_metrics(tr: list[dict]) -> dict:
    u = {"calls": 0, "tokens_in": 0, "tokens_out": 0, "cost_rub": 0.0}
    for t in tr:
        du = (t.get("done") or {}).get("usage") or {}
        for k in u:
            u[k] += du.get(k) or 0
    return {"turns": len(tr), **u,
            "t_first_ms": [t["t_first_ms"] for t in tr if t.get("t_first_ms") is not None],
            "t_answer_ms": [t["t_answer_ms"] for t in tr if t.get("t_answer_ms") is not None],
            "t_first_work_ms": [t["t_first_work_ms"] for t in tr if t.get("t_first_work_ms") is not None],
            "model": next(((t.get("done") or {}).get("model") for t in tr if (t.get("done") or {}).get("model")), None)}


def read_commit(git_dir: Path) -> str | None:
    """Commit hash from .git files (no git process)."""
    try:
        head = (git_dir / "HEAD").read_text().strip()
        if not head.startswith("ref:"):
            return head[:12]
        ref = head[4:].strip()
        p = git_dir / ref
        if p.exists():
            return p.read_text().strip()[:12]
        packed = git_dir / "packed-refs"
        if packed.exists():
            for ln in packed.read_text().splitlines():
                if ln.endswith(" " + ref):
                    return ln.split()[0][:12]
    except OSError:
        pass
    return None


def pct(xs: list[float], p: float) -> float | None:
    if not xs:
        return None
    xs = sorted(xs)
    k = (len(xs) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(xs) - 1)
    return round(xs[lo] + (xs[hi] - xs[lo]) * (k - lo), 3)


def summarize(rows: list[dict], health: dict | None, llm: ClientLLM, started: str, elapsed: float, waits_429: int) -> dict:
    res = [r["result"] for r in rows]
    by_suite: dict[str, list] = defaultdict(list)
    by_kind: dict[str, list] = defaultdict(list)
    for r in res:
        by_suite[r.get("suite") or "?"].append(r["passed"])
        by_kind["|".join(sorted(r.get("expected_kinds") or ["?"]))].append(r["passed"])
    facts = {k: sum(r["facts"][k] for r in res) for k in ("stated", "correct", "wrong", "invented")}
    mets = [r.get("metrics") or {} for r in res]
    t_ans = [x / 1000 for m in mets for x in m.get("t_answer_ms", [])]
    t_first = [x / 1000 for m in mets for x in m.get("t_first_ms", [])]
    t_work = [x / 1000 for m in mets for x in m.get("t_first_work_ms", [])]
    cost = [m.get("cost_rub", 0.0) for m in mets if m]
    tin = [m.get("tokens_in", 0) for m in mets if m]
    tout = [m.get("tokens_out", 0) for m in mets if m]
    turns = [m.get("turns", 0) for m in mets if m]
    calls = [m.get("calls", 0) for m in mets if m]
    commit = read_commit(Path(__file__).parent.parent / ".git")
    model = (health or {}).get("model") or next((m.get("model") for m in mets if m.get("model")), None)
    mean = lambda xs: round(statistics.mean(xs), 4) if xs else None  # noqa: E731
    return {
        "date": started,
        "elapsed_s": round(elapsed, 1),
        "commit": commit,
        "model": model,
        "wiring": (health or {}).get("wiring"),
        "mode": (health or {}).get("mode"),
        "n_dialogs": len(res),
        "passed": sum(r["passed"] for r in res),
        "pass_rate": round(sum(r["passed"] for r in res) / len(res), 3) if res else None,
        "pass_by_suite": {k: {"n": len(v), "passed": sum(v), "rate": round(sum(v) / len(v), 3)} for k, v in by_suite.items()},
        "pass_by_kind": {k: {"n": len(v), "passed": sum(v), "rate": round(sum(v) / len(v), 3)} for k, v in by_kind.items()},
        "facts": facts,
        "time_s": {"answer_p50": pct(t_ans, .5), "answer_p90": pct(t_ans, .9),
                   "first_event_p50": pct(t_first, .5), "first_event_p90": pct(t_first, .9),
                   "first_work_event_p50": pct(t_work, .5), "first_work_event_p90": pct(t_work, .9), "n_turns": len(t_ans)},
        "per_dialog": {"tokens_in_mean": mean(tin), "tokens_in_p90": pct(tin, .9),
                       "tokens_out_mean": mean(tout), "tokens_out_p90": pct(tout, .9),
                       "cost_rub_mean": mean(cost), "cost_rub_p90": pct(cost, .9),
                       "llm_calls_mean": mean(calls), "turns_mean": mean(turns)},
        "totals": {"tokens_in": sum(tin), "tokens_out": sum(tout), "cost_rub": round(sum(cost), 4), "llm_calls": sum(calls)},
        "closed_without_manager_share": round(sum(r["closed_without_manager"] for r in res) / len(res), 3) if res else None,
        "agent_fallbacks": sum(1 for r in res if (r.get("observed") or {}).get("agent_fallback")),
        "simulated_client": {"llm_calls": llm.calls, "tokens_in": llm.tokens_in, "tokens_out": llm.tokens_out,
                             "cost_usd": round(llm.cost, 5), "errors": llm.errors[:5]},
        "http_429_waits": waits_429,
        "failed": [{"case_id": r["case_id"], "suite": r.get("suite"), "dialog_id": r.get("dialog_id"),
                    "reasons": r["fail_reasons"]} for r in res if not r["passed"]],
        "suspects": [{"case_id": r["case_id"], "dialog_id": r.get("dialog_id"), **s} for r in res for s in r["suspects"]],
        "not_checkable": [{"case_id": r["case_id"], "check": k, "reason": v["reason"]}
                          for r in res for k, v in (r.get("checks") or {}).items() if v["ok"] is None],
    }


def render_md(s: dict) -> str:
    f = s["facts"]
    L = [f"# Eval report", "",
         f"- Date: {s['date']} (run took {s['elapsed_s']} s)",
         f"- Commit: {s['commit'] or 'none'}; selection: {s.get('selection')}",
         f"- Model: {s['model']}; mode {s['mode']}; wiring {s['wiring']}",
         f"- Dialogs: {s['n_dialogs']}, passed {s['passed']} ({_pc(s['pass_rate'])})",
         f"- Closed with no manager: {_pc(s['closed_without_manager_share'])}",
         f"- Agent safe fallbacks (checker gave up): {s['agent_fallbacks']}",
         "", "## Facts (cards and money in text, checked against data/feed.xml)", "",
         "| stated | correct | wrong | invented |", "|---|---|---|---|",
         f"| {f['stated']} | {f['correct']} | {f['wrong']} | {f['invented']} |",
         "", "## Pass rate per suite", "", "| suite | n | passed | rate |", "|---|---|---|---|"]
    L += [f"| {k} | {v['n']} | {v['passed']} | {_pc(v['rate'])} |" for k, v in sorted(s["pass_by_suite"].items())]
    L += ["", "## Pass rate per expected kind", "", "| kind | n | passed | rate |", "|---|---|---|---|"]
    L += [f"| {k} | {v['n']} | {v['passed']} | {_pc(v['rate'])} |" for k, v in sorted(s["pass_by_kind"].items())]
    t, p, tot, sc = s["time_s"], s["per_dialog"], s["totals"], s["simulated_client"]
    L += ["", "## Time per turn (seconds)", "",
          f"- Full answer: p50 {t['answer_p50']}, p90 {t['answer_p90']} over {t['n_turns']} turns",
          f"- First event (the server sends a «start» step at once): p50 {t['first_event_p50']}, p90 {t['first_event_p90']}",
          f"- First tool step or answer after «start»: p50 {t['first_work_event_p50']}, p90 {t['first_work_event_p90']}",
          "", "## Tokens and cost of the agent (from `done` events)", "",
          f"- Per dialog: tokens in mean {p['tokens_in_mean']} (p90 {p['tokens_in_p90']}), "
          f"tokens out mean {p['tokens_out_mean']} (p90 {p['tokens_out_p90']})",
          f"- Cost per dialog: mean {p['cost_rub_mean']} RUB, p90 {p['cost_rub_p90']} RUB",
          f"- Model calls per dialog: mean {p['llm_calls_mean']}; client turns per dialog: mean {p['turns_mean']}",
          f"- Totals: {tot['tokens_in']} in, {tot['tokens_out']} out, {tot['cost_rub']} RUB, {tot['llm_calls']} calls",
          f"- Simulated client (not in the agent cost): {sc['llm_calls']} model calls, "
          f"{sc['tokens_in']} in, {sc['tokens_out']} out, ${sc['cost_usd']}",
          f"- HTTP 429 waits: {s['http_429_waits']}",
          "", "## Failed cases", ""]
    if not s["failed"]:
        L.append("None.")
    for x in s["failed"]:
        L.append(f"- **{x['case_id']}** ({x['suite']}, dialog `{x['dialog_id']}`)")
        L += [f"  - {r}" for r in x["reasons"]]
    L += ["", "## Suspects in answer text", "",
          "Money suspects count as invented facts and fail the case. Article and version suspects are listed for review.", ""]
    if not s["suspects"]:
        L.append("None.")
    for x in s["suspects"]:
        L.append(f"- {x['case_id']} t{x['turn']} [{x['kind']}{', FAIL' if x['fails'] else ''}] `{x['value']}`: …{x['snippet']}…")
    if s["not_checkable"]:
        L += ["", "## Not checkable", ""] + [f"- {x['case_id']} {x['check']}: {x['reason']}" for x in s["not_checkable"]]
    return "\n".join(L) + "\n"


def _pc(x: float | None) -> str:
    return "n/a" if x is None else f"{x * 100:.1f} %"


async def main_async(a: argparse.Namespace) -> int:
    load_dotenv()
    cases = load_cases(a.suite)
    if a.case:
        cases = [c for c in cases if c["id"] in a.case]
    if a.limit:
        cases = cases[: a.limit]
    feed = build_index(a.feed)
    api = ApiClient(a.base_url, manager_token=os.getenv("MANAGER_TOKEN"))
    health = await api.healthz()
    if health is None:
        print(f"server not reachable at {a.base_url}/healthz")
        await api.close()
        return 2
    llm = ClientLLM(enabled=not a.no_client_llm, max_calls=a.client_llm_max)
    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    t0 = time.monotonic()
    sem = asyncio.Semaphore(a.concurrency)
    Path(a.jsonl).parent.mkdir(parents=True, exist_ok=True)
    rows: list[dict] = []

    async def one(c: dict) -> None:
        async with sem:
            row = await play(c, api, feed, llm)
        rows.append(row)
        with open(a.jsonl, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
        r = row["result"]
        print(f"{'PASS' if r['passed'] else 'FAIL'} {r['case_id']} " + ("; ".join(r["fail_reasons"])[:200]), flush=True)

    await asyncio.gather(*(one(c) for c in cases))
    await api.close()
    order = {c["id"]: i for i, c in enumerate(cases)}
    rows.sort(key=lambda r: order.get(r["result"]["case_id"], 0))
    s = summarize(rows, health, llm, started, time.monotonic() - t0, api.waits_429)
    s["jsonl"] = a.jsonl
    s["suite"] = a.suite
    s["selection"] = f"suite={a.suite}" + (f", cases={a.case}" if a.case else "") + (f", limit={a.limit}" if a.limit else "")
    Path(a.out).write_text(render_md(s), encoding="utf-8")
    Path(a.out).with_name("last_run.json").write_text(json.dumps(s, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    print(f"\npassed {s['passed']}/{s['n_dialogs']}  facts {s['facts']}  cost/dialog {s['per_dialog']['cost_rub_mean']} RUB  -> {a.out}")
    return 0


def main() -> None:
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base-url", default="http://localhost:8080")
    ap.add_argument("--suite", default="all", help="all | customer | real | control (comma list ok)")
    ap.add_argument("--out", default="eval/report.md")
    ap.add_argument("--jsonl", default=f"eval/runs/{ts}.jsonl")
    ap.add_argument("--concurrency", type=int, default=2)
    ap.add_argument("--limit", type=int)
    ap.add_argument("--case", nargs="*", help="run only these case ids")
    ap.add_argument("--feed", default=str(DEFAULT_FEED))
    ap.add_argument("--no-client-llm", action="store_true", help="simulated client uses rules only")
    ap.add_argument("--client-llm-max", type=int, default=20)
    raise SystemExit(asyncio.run(main_async(ap.parse_args())))


if __name__ == "__main__":
    main()
