"""Read eval runs for the documents: the run summary, its per-case JSONL, the model reports.

USAGE (library; used by tools/cost_sheet.py and tools/update_readme.py)
    from runs import load_run, real_outcomes, wilson, parse_report

Rules
- A run with fewer than MIN_DIALOGS dialogs is a partial rerun. `load_run` refuses it unless allow_small=True,
  so no table is built from a partial run by mistake.
- The per-case JSONL can hold more than one pass of the same case (a rerun appends). The LAST record of each
  case id counts; this is the pass that the summary describes.
- «Closed with no manager» on real client requests counts ONLY an offer card or a knowledge-base answer.
  A dialog that ends with a clarifying question is NOT closed.
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MIN_DIALOGS = 60

# Hand-off reason codes that follow the shop owner's own rules (kick-off 2026-11-26): no price = manager,
# not in the catalog, special terms (discount > 5 %, deferral), tender, extra documents, the client asks for a person.
OWNER_RULE_CODES = {"no_price", "not_in_catalog", "special_terms", "tender", "documents", "client_request"}
OUTCOMES = ("offer", "kb", "question", "handoff_rule", "handoff_other", "other")
OUTCOME_RU = {
    "offer": "закрыт карточкой предложения",
    "kb": "закрыт ответом из базы знаний",
    "question": "закончился вопросом клиенту",
    "handoff_rule": "передан менеджеру по правилу заказчика",
    "handoff_other": "передан менеджеру по другой причине",
    "other": "другое (ответ без карточки, источника и вопроса)",
}


class SmallRunError(SystemExit):
    pass


def load_run(path: str | Path, *, allow_small: bool = False) -> dict:
    p = Path(path)
    run = json.loads(p.read_text())
    n = int(run.get("n_dialogs") or 0)
    if n < MIN_DIALOGS and not allow_small:
        raise SmallRunError(
            f"{p}: the run has {n} dialogs, fewer than {MIN_DIALOGS}. This is a partial rerun, so the documents "
            f"are NOT rebuilt from it. Run the full eval first (make eval), or pass --allow-small on purpose.")
    if run.get("schema") and run.get("source_jsonl") and not run.get("jsonl"):
        # a run summary of eval/summaries/ (tools/summarize_run.py) used as the source run
        run["jsonl"] = f"eval/runs/{run['source_jsonl']}"
    run["_path"] = str(p)
    return run


def load_cases(jsonl: str | Path) -> list[dict]:
    """Per-case records of a run JSONL, the last record of each case id, in first-seen order."""
    last: dict[str, dict] = {}
    for line in Path(jsonl).read_text().splitlines():
        if not line.strip():
            continue
        rec = json.loads(line)
        cid = (rec.get("case") or {}).get("id") or (rec.get("result") or {}).get("case_id") or str(len(last))
        last[cid] = rec
    return list(last.values())


def run_jsonl(run: dict) -> Path | None:
    j = run.get("jsonl")
    if not j:
        return None
    p = Path(j)
    return p if p.is_absolute() else ROOT / p


def classify_dialog(rec: dict) -> tuple[str, str | None]:
    """Outcome of one dialog and its hand-off code. A hand-off in ANY turn makes the dialog a hand-off."""
    turns = rec.get("transcript") or []
    for t in turns:
        a = t.get("answer") or {}
        if a.get("handoff"):
            code = a.get("handoff_code")
            return ("handoff_rule" if code in OWNER_RULE_CODES else "handoff_other"), code
    if (rec.get("result") or {}).get("observed", {}).get("handoff"):
        return "handoff_other", None
    a = (turns[-1].get("answer") if turns else None) or {}
    if a.get("cards"):
        return "offer", None
    if any(str(s.get("id", "")).startswith("kb:") for s in a.get("sources") or []):
        return "kb", None
    if "?" in (a.get("text") or ""):
        return "question", None
    return "other", None


def real_outcomes(records: list[dict], suite: str = "real") -> dict:
    """Counts of the outcomes over the dialogs of one suite (default: the real client requests)."""
    rows = [r for r in records if (r.get("case") or {}).get("suite", (r.get("result") or {}).get("suite")) == suite]
    counts = {k: 0 for k in OUTCOMES}
    codes: dict[str, int] = {}
    for r in rows:
        k, code = classify_dialog(r)
        counts[k] += 1
        if k.startswith("handoff"):
            codes[str(code)] = codes.get(str(code), 0) + 1
    n = len(rows)
    closed = counts["offer"] + counts["kb"]
    lo, hi = wilson(closed, n)
    return {"n": n, "counts": counts, "codes": codes, "closed": closed,
            "closed_share": closed / n if n else 0.0, "ci_low": lo, "ci_high": hi}


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """Wilson score interval for a share k/n (95 % by default). n = 0 gives (0, 1)."""
    if n <= 0:
        return 0.0, 1.0
    p = k / n
    den = 1 + z * z / n
    mid = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return max(0.0, mid - half), min(1.0, mid + half)


def find_report(run: dict) -> str:
    """The markdown report of the run: eval/report.md or eval/runs/*.md whose header names the same commit."""
    commit = run.get("commit") or ""
    cands = [ROOT / "eval" / "report.md", *sorted((ROOT / "eval" / "runs").glob("*.md"))]
    for p in cands:
        if p.exists() and commit and f"Commit: {commit}" in p.read_text()[:600]:
            return str(p.relative_to(ROOT))
    return "eval/report.md"


_NUM = r"([0-9]+(?:\.[0-9]+)?)"


def parse_report(path: str | Path) -> dict:
    """Numbers of an eval report written by eval/run.py (header, facts table, time, tokens and cost)."""
    t = Path(path).read_text()

    def g(pat: str, cast=float, default=None):
        m = re.search(pat, t)
        return cast(m.group(1)) if m else default

    out = {
        "date": g(r"- Date: (\S+)", str),
        "commit": g(r"- Commit: ([0-9a-f]{6,40})", str),
        "model": g(r"- Model: ([^;]+);", str),
        "n_dialogs": g(r"- Dialogs: (\d+)", int),
        "passed": g(r"- Dialogs: \d+, passed (\d+)", int),
        "closed_share": g(r"- Closed with no manager: " + _NUM, float),
        "fallbacks": g(r"safe fallbacks \(checker gave up\): (\d+)", int),
        "answer_p50": g(r"Full answer: p50 " + _NUM),
        "answer_p90": g(r"Full answer: p50 [0-9.]+, p90 " + _NUM),
        "tokens_in": g(r"tokens in mean " + _NUM),
        "tokens_out": g(r"tokens out mean " + _NUM),
        "cost_rub": g(r"Cost per dialog: mean " + _NUM),
        "calls": g(r"Model calls per dialog: mean " + _NUM),
    }
    m = re.search(r"\| stated \| correct \| wrong \| invented \|\n\|[-|]+\|\n\| (\d+) \| (\d+) \| (\d+) \| (\d+) \|", t)
    if m:
        out["facts"] = {"stated": int(m[1]), "correct": int(m[2]), "wrong": int(m[3]), "invented": int(m[4])}
    if out["closed_share"] is not None:
        out["closed_share"] /= 100
    return out
