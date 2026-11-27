"""Write a compact summary of one eval run: ids and numbers only, no dialog text. The summaries live in git.

USAGE
    uv run python tools/summarize_run.py eval/runs/wave5_2026-11-26.jsonl \
        --summary eval/last_run.json --out eval/summaries/wave5_2026-11-26.json
    uv run python tools/summarize_run.py eval/runs/gigachat_2026-11-26_v2.jsonl \
        --report eval/report_gigachat.md --provider gigachat --out eval/summaries/gigachat_2026-11-26_v2.json
    uv run python tools/summarize_run.py eval/runs/selfhosted_2026-11-26.jsonl \
        --report eval/report_selfhosted.md --provider llamacpp --commit 79b612b \
        --out eval/summaries/selfhosted_2026-11-26.json
    uv run python tools/summarize_run.py <run.jsonl> --out <file> --check   # exit 1 if <file> differs

Why: the per-case JSONL of a run (eval/runs/, not in git) holds the dialog text. A juror who clones the repository
has no JSONL, so the documents read the model rows from these summaries (tools/cost_sheet.py, tools/update_readme.py).

What a summary holds: model, provider, date, commit, suite sizes, pass counts per suite, per expected kind and per
check, fact counts, latency p50 / p90, model calls per dialog and per turn, tokens in / out, cost per dialog in RUB
and USD with the rate, the outcomes of the real client requests, hand-off counts by reason code, the КП share, the
failed case ids with the names of the failed checks, and the split of model calls by step for the cost sheet.
Per turn (since 2026-11-27): how many turns used 0 / 1 / 2+ model calls (`turns_by_model_calls`), the answer path
of each turn as eval/run.py logs it (`turns_by_path`: fast_* = rule by code, no model; one_call; multi), the turns
where code ran a tool before the first model call (`turns_with_prefetch`), and the input tokens read from the
provider's prompt cache (`totals.tokens_cached`).
Since 2026-11-27 also: `mode`, `settings` (from --setting: reasoning, timeouts, concurrency), `simulated_client`
(turns per client rule; kind «model and rules» when the model-played client wrote a turn), `turns_degraded` (turns
where the whole model chain gave no answer in time and code answered: a timeout or a provider error).
What it never holds: client messages, agent answers, product names, fail reasons in words.

Rules (same as eval/run.py and tools/runs.py):
- a JSONL can hold more than one pass of a case; the LAST record of each case id counts;
- means are rounded to 4 digits, percentiles to 3 digits, as in eval/run.py;
- date and commit come from --summary (eval/last_run.json) or --report (eval/report_*.md); --commit wins.
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import runs  # noqa: E402

ROOT = runs.ROOT
SUMMARY_DIR = ROOT / "eval" / "summaries"
SCHEMA = 1
MAX_STR = 120


def pct(xs: list[float], p: float) -> float | None:
    """Percentile with linear interpolation, the same formula as eval/run.py."""
    if not xs:
        return None
    xs = sorted(xs)
    k = (len(xs) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(xs) - 1)
    return round(xs[lo] + (xs[hi] - xs[lo]) * (k - lo), 3)


def _mean(xs: list[float]) -> float | None:
    return round(statistics.mean(xs), 4) if xs else None


def _metrics(rec: dict) -> dict:
    """Per-dialog metrics: the stored `result.metrics`, else computed from the turns (old JSONL)."""
    m = (rec.get("result") or {}).get("metrics")
    if m:
        return m
    u = {"turns": 0, "calls": 0, "tokens_in": 0, "tokens_out": 0, "cost_rub": 0.0,
         "t_answer_ms": [], "t_first_work_ms": []}
    for t in rec.get("transcript") or []:
        u["turns"] += 1
        du = (t.get("done") or {}).get("usage") or {}
        for k in ("calls", "tokens_in", "tokens_out", "cost_rub"):
            u[k] += du.get(k) or 0
        for k in ("t_answer_ms", "t_first_work_ms"):
            if t.get(k) is not None:
                u[k].append(t[k])
    return u


def _model(recs: list[dict]) -> str | None:
    for r in recs:
        m = ((r.get("result") or {}).get("metrics") or {}).get("model")
        if m:
            return m
        for t in r.get("transcript") or []:
            m = (t.get("done") or {}).get("model")
            if m:
                return m
    return None


def step_split(recs: list[dict], db: Path | None) -> dict | None:
    """Split of the model calls by step (tool choice / final answer / rejected answer) from the `steps` table.

    None when the database is missing or covers no dialog of the run: then the cost sheet uses one total row."""
    if not db or not db.exists():
        return None
    import cost_sheet as cs  # noqa: PLC0415
    per: dict[str, dict] = {}
    for rec in recs:
        for t in rec.get("transcript") or []:
            d = t.get("done") or {}
            if not d.get("dialog_id"):
                continue
            u = per.setdefault(d["dialog_id"], {"calls": 0, "tokens_in": 0, "tokens_out": 0, "cost_rub": 0.0})
            for k in u:
                u[k] += (d.get("usage") or {}).get(k, 0) or 0
    tot = {"llm_calls": sum(u["calls"] for u in per.values()), "tokens_in": sum(u["tokens_in"] for u in per.values()),
           "tokens_out": sum(u["tokens_out"] for u in per.values()), "cost_rub": sum(u["cost_rub"] for u in per.values())}
    rows, note = cs.split_rows({"totals": tot}, per, db)
    m = re.search(r"(\d+) of \d+ dialogs have tool steps", note)
    if not m or int(m.group(1)) == 0:
        return None
    keys = {"Выбор инструментов": "tool", "Финальный ответ": "final", "Ответ, отклонённый": "check"}
    out = {}
    for r in rows:
        k = next(v for p, v in keys.items() if r["step"].startswith(p))
        out[k] = {"calls": r["calls"], "tokens_in": r["tokens_in"], "tokens_out": r["tokens_out"],
                  "cost_rub": round(r["cost_rub"], 4)}
    return {"rows": out, "dialogs_with_tool_steps": int(m.group(1)), "dialogs": len(per)}


def summarize(recs: list[dict], *, run_id: str, provider: str | None, model: str | None, date: str | None,
              commit: str | None, eval_usd_rub: float | None, source: str, split: dict | None = None,
              mode: str | None = None, settings: dict | None = None) -> dict:
    res = [r.get("result") or {} for r in recs]
    suites: dict[str, list[bool]] = defaultdict(list)
    kinds: dict[str, list[bool]] = defaultdict(list)
    checks: dict[str, dict] = {}
    for r in res:
        suites[r.get("suite") or "?"].append(bool(r.get("passed")))
        kinds["|".join(sorted(r.get("expected_kinds") or ["?"]))].append(bool(r.get("passed")))
        for name, v in (r.get("checks") or {}).items():
            c = checks.setdefault(name, {"n": 0, "passed": 0, "failed": 0, "not_checkable": 0})
            c["n"] += 1
            ok = (v or {}).get("ok")
            c["passed" if ok is True else "failed" if ok is False else "not_checkable"] += 1
    facts = {k: sum((r.get("facts") or {}).get(k, 0) for r in res) for k in ("stated", "correct", "wrong", "invented")}
    mets = [_metrics(r) for r in recs]
    t_ans = [x / 1000 for m in mets for x in m.get("t_answer_ms", [])]
    t_work = [x / 1000 for m in mets for x in m.get("t_first_work_ms", [])]
    cost = [m.get("cost_rub", 0.0) for m in mets]
    tin = [m.get("tokens_in", 0) for m in mets]
    tout = [m.get("tokens_out", 0) for m in mets]
    turns = [m.get("turns", 0) for m in mets]
    calls = [m.get("calls", 0) for m in mets]
    n = len(res)
    handoffs: dict[str, int] = {}
    kp = 0
    for rec in recs:
        k, code = runs.classify_dialog(rec)
        if k.startswith("handoff"):
            handoffs[str(code)] = handoffs.get(str(code), 0) + 1
        kp += bool(((rec.get("result") or {}).get("observed") or {}).get("kp"))
    real = runs.real_outcomes(recs)
    cost_mean = _mean(cost)
    per_turn = turn_calls(recs)
    return {
        "schema": SCHEMA,
        "id": run_id,
        "source_jsonl": source,
        "model": model,
        "provider": provider,
        "date": date,
        "commit": commit,
        "mode": mode or "auto",
        "settings": dict(sorted((settings or {}).items())),
        "simulated_client": per_turn["client"],
        "n_dialogs": n,
        "passed": sum(bool(r.get("passed")) for r in res),
        "pass_rate": round(sum(bool(r.get("passed")) for r in res) / n, 3) if n else None,
        "pass_by_suite": {k: {"n": len(v), "passed": sum(v)} for k, v in sorted(suites.items())},
        "pass_by_kind": {k: {"n": len(v), "passed": sum(v)} for k, v in sorted(kinds.items())},
        "pass_by_check": dict(sorted(checks.items())),
        "facts": facts,
        "time_s": {"answer_p50": pct(t_ans, .5), "answer_p90": pct(t_ans, .9),
                   "first_work_event_p50": pct(t_work, .5), "first_work_event_p90": pct(t_work, .9),
                   "n_turns": len(t_ans)},
        "per_dialog": {"tokens_in_mean": _mean(tin), "tokens_in_p90": pct(tin, .9),
                       "tokens_out_mean": _mean(tout), "tokens_out_p90": pct(tout, .9),
                       "cost_rub_mean": cost_mean, "cost_rub_p90": pct(cost, .9),
                       "llm_calls_mean": _mean(calls), "turns_mean": _mean(turns)},
        "llm_calls_per_turn": round(sum(calls) / sum(turns), 4) if sum(turns) else None,
        "totals": {"tokens_in": sum(tin), "tokens_out": sum(tout), "cost_rub": round(sum(cost), 4),
                   "llm_calls": sum(calls), "tokens_cached": per_turn["tokens_cached"]},
        "turns_by_model_calls": per_turn["by_calls"],
        "turns_by_path": per_turn["by_path"],
        "turns_with_prefetch": per_turn["prefetch"],
        "turns_degraded": per_turn["degraded"],
        "cost_per_dialog": {"rub": cost_mean, "usd": (round(cost_mean / eval_usd_rub, 6)
                                                      if cost_mean is not None and eval_usd_rub else None),
                            "usd_rub": eval_usd_rub},
        "cost_by_turns": by_turns(turns, cost, tin, tout),
        "closed_without_manager_share": (round(sum(bool(r.get("closed_without_manager")) for r in res) / n, 3)
                                         if n else None),
        "agent_fallbacks": sum(1 for r in res if (r.get("observed") or {}).get("agent_fallback")),
        "kp_share": round(kp / n, 6) if n else None,
        "real": {"n": real["n"], "counts": real["counts"], "codes": dict(sorted(real["codes"].items())),
                 "closed": real["closed"]},
        "handoffs_by_code": dict(sorted(handoffs.items())),
        "failed": [{"case_id": r.get("case_id"), "suite": r.get("suite"),
                    "checks": sorted(k for k, v in (r.get("checks") or {}).items() if (v or {}).get("ok") is False)}
                   for r in res if not r.get("passed")],
        "step_split": split,
    }


def by_turns(turns: list[int], cost: list[float], tin: list[int], tout: list[int]) -> dict:
    """Dialogs grouped by their number of client turns: count, mean cost (RUB) and mean tokens per dialog."""
    groups: dict[int, list[int]] = defaultdict(list)
    for i, t in enumerate(turns):
        groups[int(t)].append(i)
    return {str(t): {"n": len(ix), "cost_rub_mean": _mean([cost[i] for i in ix]),
                     "tokens_in_mean": _mean([tin[i] for i in ix]), "tokens_out_mean": _mean([tout[i] for i in ix])}
            for t, ix in sorted(groups.items())}


def turn_calls(recs: list[dict]) -> dict:
    """Per client turn: model calls (0 / 1 / 2+), the answer path, code prefetch, cached input tokens."""
    by_calls = {"0": 0, "1": 0, "2+": 0}
    by_path: dict[str, int] = {}
    prefetch = cached = degraded = 0
    client: dict[str, int] = {}
    logged = False  # runs before the code prefetch did not log `path` and `prefetch`: then both stay None
    for rec in recs:
        for t in rec.get("transcript") or []:
            if t.get("t_answer_ms") is None and not t.get("done"):
                continue  # a turn the server refused (for example HTTP 413): no answer time, no model call
            d = t.get("done") or {}
            u = d.get("usage") or {}
            k = int(u.get("calls") or 0)
            by_calls["0" if k == 0 else "1" if k == 1 else "2+"] += 1
            logged = logged or "path" in d
            path = str(d.get("path") or ("no_model" if k == 0 else "one_call" if k == 1 else "multi"))
            by_path[path] = by_path.get(path, 0) + 1
            prefetch += bool(d.get("prefetch"))
            degraded += bool(d.get("degraded"))
            rule = str(t.get("client_rule") or "none")
            client[rule] = client.get(rule, 0) + 1
            cached += int(u.get("tokens_cached") or 0)
    return {"by_calls": by_calls, "by_path": dict(sorted(by_path.items())) if logged else None,
            "prefetch": prefetch if logged else None,
            "tokens_cached": cached, "degraded": degraded,
            "client": {"by_rule": dict(sorted(client.items())),
                       "kind": "model and rules" if client.get("llm") else "rules only"}}


def leaks(obj, path: str = "") -> list[str]:
    """Strings that look like chat text: longer than MAX_STR, or a Cyrillic phrase of 3+ words."""
    out = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            out += leaks(k, f"{path}.<key>")
            out += leaks(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            out += leaks(v, f"{path}[{i}]")
    elif isinstance(obj, str):
        if len(obj) > MAX_STR:
            out.append(f"{path}: string of {len(obj)} characters")
        if re.search(r"[А-Яа-яЁё]+[\s,.:;!?-]+[А-Яа-яЁё]+[\s,.:;!?-]+[А-Яа-яЁё]+", obj):
            out.append(f"{path}: Cyrillic phrase")
    return out


def build(a: argparse.Namespace) -> dict:
    jsonl = Path(a.jsonl)
    recs = runs.load_cases(jsonl)
    date = commit = model = mode = None
    old_out = json.loads(Path(a.out).read_text()) if Path(a.out).exists() else {}
    if old_out.get("source_jsonl") != jsonl.name:
        old_out = {}
    if a.summary:
        s = json.loads(Path(a.summary).read_text())
        if Path(s.get("jsonl") or "").name == jsonl.name:
            date, commit, model, mode = s.get("date"), s.get("commit"), s.get("model"), s.get("mode")
        elif a.keep_meta and old_out:
            print(f"note: {a.summary} names {s.get('jsonl')!r}; date and commit kept from {a.out}", file=sys.stderr)
        else:
            raise SystemExit(f"{a.summary} names the JSONL {s.get('jsonl')!r}, not {jsonl.name}")
    if a.keep_meta and old_out:
        date, commit = date or old_out.get("date"), commit or old_out.get("commit")
        model, mode = model or old_out.get("model"), mode or old_out.get("mode")
    if a.report:
        r = runs.parse_report(a.report)
        date, commit, model = date or r.get("date"), commit or r.get("commit"), model or r.get("model")
    model = a.model or model or _model(recs)
    commit = a.commit or commit
    rate = a.eval_usd_rub
    if rate is None:
        import cost_sheet as cs  # noqa: PLC0415
        rate = cs.env_usd_rub()
    if a.keep_split:
        old = Path(a.out)
        split = json.loads(old.read_text()).get("step_split") if old.exists() else None
    else:
        split = step_split(recs, Path(a.dialogs_db) if a.dialogs_db else None)
    out = summarize(recs, run_id=a.id or jsonl.stem, provider=a.provider, model=(model or "").strip() or None,
                    date=date, commit=commit, eval_usd_rub=rate, source=jsonl.name, split=split, mode=mode,
                    settings=dict(x.split("=", 1) for x in a.setting or []))
    bad = leaks(out)
    if bad:
        raise SystemExit("summary holds text that looks like chat text:\n  " + "\n  ".join(bad))
    return out


def dump(obj: dict) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=1) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("jsonl", help="per-case JSONL of the run (eval/runs/*.jsonl)")
    ap.add_argument("--out", required=True, help="summary file, eval/summaries/<run id>.json")
    ap.add_argument("--id", help="run id (default: the JSONL file name without .jsonl)")
    ap.add_argument("--summary", help="run summary JSON written by eval/run.py (eval/last_run.json): date, commit")
    ap.add_argument("--report", help="markdown report written by eval/run.py (eval/report_*.md): date, commit")
    ap.add_argument("--provider", default="openrouter", help="LLM_PROVIDER of the run: openrouter, gigachat, llamacpp")
    ap.add_argument("--model", help="model id (default: from --summary / --report / the JSONL)")
    ap.add_argument("--commit", help="commit of the code that ran (wins over --summary and --report)")
    ap.add_argument("--eval-usd-rub", type=float,
                    help="RUB per USD that the app used for cost_rub during the run (default: USD_RUB of the env)")
    ap.add_argument("--dialogs-db", default=str(ROOT / "var" / "dialogs.sqlite"),
                    help="dialogs database with the `steps` table, for the split by step (optional)")
    ap.add_argument("--keep-split", action="store_true",
                    help="reuse `step_split` of the existing --out file (the dialogs database of that run may be gone)")
    ap.add_argument("--keep-meta", action="store_true",
                    help="keep date, commit, model and mode of the existing --out file (same JSONL) when --summary "
                         "names another run (eval/last_run.json is overwritten by each eval run)")
    ap.add_argument("--setting", action="append", metavar="KEY=VALUE",
                    help="a setting of the run that the JSONL does not hold (for example LLM_REASONING=off); repeatable")
    ap.add_argument("--check", action="store_true", help="do not write; exit 1 if --out differs")
    a = ap.parse_args(argv)
    text = dump(build(a))
    out = Path(a.out)
    if a.check:
        same = out.exists() and out.read_text() == text
        print(("up to date: " if same else "out of date: ") + str(out))
        return 0 if same else 1
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text)
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
