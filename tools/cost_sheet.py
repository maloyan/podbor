"""Fill the organizer's cost sheet and build the economics tables from ONE measured eval run.

USAGE
    uv run python tools/cost_sheet.py --usd-rub 82.313                     # xlsx + recalculation + check
    uv run python tools/cost_sheet.py --usd-rub 82.313 --economics         # all tables of docs/ECONOMICS.md
    uv run python tools/cost_sheet.py --usd-rub 82.313 --models-md         # three measured model rows
    uv run python tools/cost_sheet.py --usd-rub 82.313 --form              # section 4 of docs/FORM.md
    uv run python tools/cost_sheet.py --usd-rub 82.313 --json              # machine-readable summary
    uv run python tools/cost_sheet.py --usd-rub 82.313 --rate 700          # the customer's own hourly cost, ₽
    uv run python tools/cost_sheet.py --usd-rub 82.313 --load-a 83 --load-b 1500 --load-c 15000
    uv run python tools/cost_sheet.py --usd-rub 82.313 --run eval/runs/last_run.json   # another run summary

Unit: one «запрос» = ONE CLIENT DIALOG, from the first message to the selection or the hand-off.

Guard: a run with fewer than 60 dialogs is a partial rerun. The tool stops with a message unless --allow-small.

Sources (nothing is hard-coded except the assumptions below, each with a flag):
- the run summary (default eval/last_run.json): dialogs, totals of calls, tokens and cost (provider `usage.cost`,
  so cache discounts are inside), commit, date, model.
- eval/summaries/<run id>.json (in git; written by tools/summarize_run.py from the run JSONL): the КП share, the
  outcome of each REAL client request (offer, knowledge-base answer, question, hand-off by the owner's rule, other
  hand-off), the eval USD rate, the split of the model calls by step for the sheet rows. The run id is the name of
  the JSONL that the run summary names (`jsonl`). With no summary file the tool reads the JSONL itself (eval/runs/,
  not in git) and says so; a fresh clone has only the summaries, so `make docs` gives the same numbers there.
  «Closed with no manager» = offer or knowledge-base answer on real requests only; a question is not closed.
- app/agent/models.yaml: list prices per 1M tokens; TOOL_PRESETS below for the measured models with no preset there.
- the summaries named in ALT_RUNS: the same weights on own hardware (selfhosted_2026-11-26) and two closed reference
  models (claude-haiku-5.5, GigaChat-2-Max) that the stand does not use (organizer's open-weights rule, 27.11).

The template formula is C*(D*F+E*G)/1e6*rate, with no cache term. When the run summary holds the cached input
tokens (`totals.tokens_cached`, the provider's own counter) and the sheet has one total row, the tool writes TWO rows:
row 9 = new input tokens and output at the LIST price, row 10 = input read from the prompt cache, price cell
`=F9*<factor>` (factor = cache read price / input price of the preset, `cache_factor`: 0.1 for Anthropic, 0.9833 for
Qwen3.8-27B on OpenRouter). So the price cells show the list price and the cache
discount is a visible factor; the sum still reproduces the billed cost per dialog (checked within CHECK_LIMIT = 12 %:
the run of commit 6009edc with reasoning off had 84 % cached input and the provider billed 7 % below the list price
of OpenRouter (limit widened 5 % -> 10 % then); the run of commit 4dabbc3 has 94 % cached input and the provider
billed 0,224 RUB per dialog against 0,248 RUB at the list price, 10,8 % below it (limit widened 10 % -> 12 % on
2026-11-28); the comment rows print both numbers). With no
cached count (an old summary), or with a split by step, the tool writes the EFFECTIVE input price instead (billed
cost minus output at list price, divided by input tokens). After the fill, LibreOffice (headless) recalculates the formulas, so the file carries cached
values; without LibreOffice the tool writes the cached values into the sheet XML itself (`--recalc xml`).
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from collections import defaultdict
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import runs  # noqa: E402

ROOT = runs.ROOT
DEFAULT_TEMPLATE = ROOT.parent / "data" / "cost_template" / "ИИкузница — калькулятор экономики решения.xlsx"
DEFAULT_OUT = ROOT / "docs" / "cost" / "ИИкузница_калькулятор_Подбор.xlsx"


def source_run() -> Path:
    """The source run of the documents: eval/summaries/<SOURCE_RUN>.json, SOURCE_RUN from tools/Makefile.inc (the one
    switch; eval/last_run.json is overwritten by each eval run, so it is not the default)."""
    m = re.search(r"(?m)^SOURCE_RUN \?= *(\S+)", (ROOT / "tools" / "Makefile.inc").read_text())
    if not m:
        raise SystemExit("tools/Makefile.inc: no line «SOURCE_RUN ?= <run id>»")
    return ROOT / "eval" / "summaries" / f"{m.group(1)}.json"
# Three loads, dialogs per month. A is the PRIMARY case: the base of the headline numbers. B and C are scale cases.
#   A: «500 обращений за полгода» (organizer, task chat, 2026-11-26, in writing; the owner said the same at the
#      kick-off; 495 records in the given data) = 500 / 6 months
#   B: task card: 1000-2000 requests a month in all channels, middle = 1 500
#   C: task slide: ~500 requests a day × 30 days
LOAD_A, LOAD_B, LOAD_C = 83, 1500, 15000
LOADS = (LOAD_A, LOAD_B, LOAD_C)
LOAD_NAMES = ("A", "B", "C")
LOAD_SOURCES = ("основной: 500 за полгода, организатор 26.11", "масштаб: карточка, 1000-2000 в месяц",
                "масштаб: слайд, ~500 в день")
ORG_SRC = "ответ организатора в чате задачи, 26.11"
# The organizer to a participant (task chat, 2026-11-26): «5-7 тыс на полгода — OK» for the model cost.
ORG_MODEL_OK_HALF_YEAR = (5000.0, 7000.0)
DAYS_MONTH = 30.0
OWNER_REQUESTS, OWNER_MIN = 500, 30.0  # the owner's baseline at the kick-off: «сокращаем 500 умножить на 30»
TEAM = (6, 8)                          # support team, also serves mail (owner at the kick-off)
CHECK_LIMIT = 0.12  # sheet total vs billed cost per dialog, share (module docstring says why 12 %)
CACHE_READ_FACTOR = 0.1  # Anthropic prompt-cache read price = 0.1 × input price; used when a preset has no cache_read

# Assumptions (docs/ECONOMICS.md names the source of each; CLI flags change them).
SERVER_RUB_MONTH = 5480.0      # Timeweb Cloud MSK Ultra 50: 2 vCPU, 4 GB, 50 GB NVMe (timeweb.cloud, 2026-11-26)
SALARY_LOW, SALARY_HIGH = 70000.0, 120000.0   # RUB per month gross, chat support / inside sales, Moscow (hh.ru)
EMPLOYER_TAX = 0.302           # insurance contributions 30 % + accident insurance 0.2 %
HOURS_MONTH = 165.0            # 40-hour week; also the hours of one full-time person
MIN_LOW, MIN_HIGH = 15.0, 30.0  # minutes per dialog (task card; the owner says 30)
KB_HOURS_WEEK = 2.0            # owner of the knowledge base on the shop side (assumption)
OPS_HOURS_MONTH = 8.0          # monitoring, feed checks, model and prompt updates (assumption)
# Own contour, one RTX 3090 (docs/MODEL_CHOICE.md, estimates): used card + share of a server 150 000 ₽ / 36 months,
# idle power 100 W 24/7 at 9 ₽/kWh, about 21 s of GPU at 0.45 kW per dialog.
OWN_HW_RUB_MONTH, OWN_IDLE_RUB_MONTH, OWN_RUB_PER_DIALOG = 4200.0, 650.0, 0.03
# Own contour, rented: a GPU server in an RF cloud (public price page, read 2026-11-26; VAT not stated there).
GPU_RENT_RUB_MONTH = 50932.80
GPU_RENT_SRC = ("immers.cloud (свой ЦОД в Москве), конфигурация rtx3090-1.8.32.160: 8 vCPU, 32 ГБ, 160 ГБ, "
                "1 × RTX 3090; 70,74 ₽ в час, 50 932,80 ₽ в месяц; https://immers.cloud/gpu/3090/, прочитано "
                "26.11.2026; НДС на странице не указан")
# Queue estimate for the own contour: one GPU serves ONE dialog turn at a time (llama.cpp, docs/MODEL_CHOICE.md).
GPU_S_PER_CALL = 3.3     # server time per model call, p50 over 471 calls (measured, docs/MODEL_CHOICE.md)
WORK_HOURS_DAY = 10.0    # dialogs come in 10 hours of a day (assumption)
PEAK_FACTOR = 2.0        # the busiest hour has 2 × the mean hourly flow (assumption)
RHO_TARGET = 0.5         # target GPU load in the busiest hour; at 0.5 the mean wait in a queue ≈ one service time

# The other measured runs. `ref: True` = a closed-weights model: a reference row only. The organizer's rule (task
# chat, 27.11, message 115) allows only open-weights models with an open licence on the stand, so a reference row
# never counts as a way to run the product (sections G, I of docs/ECONOMICS.md, section 4 of docs/FORM.md).
ALT_RUNS = (
    {"key": "own", "label": "Qwen3.8-27B Q4, 1 × RTX 3090", "contour": "те же веса на своём сервере (llama.cpp)",
     "report": "eval/report_selfhosted.md", "summary": "eval/summaries/selfhosted_2026-11-26.json",
     "price": "оборудование и электричество, оценка", "cost": "own"},
    {"key": "haiku", "label": "claude-haiku-5.5", "contour": "закрытые веса, облако за рубежом",
     "report": "eval/runs/report_open_haiku_ref_all.md", "summary": "eval/summaries/open_haiku_ref_all_2026-11-27.json",
     "price": "счётчик usage OpenRouter, с кэшем промпта", "cost": "tokens", "ref": True},
    {"key": "gigachat", "label": "GigaChat-2-Max", "contour": "закрытые веса, облако в РФ (Сбер)",
     "report": "eval/runs/report_giga_w11_all.md", "summary": "eval/summaries/giga_w11_all_2026-11-27.json",
     "price": "прайс 650 ₽ за 1 млн токенов с НДС, кэш не оплачивается", "cost": "tokens", "ref": True},
)

# Prices of models that ran the eval but have no preset in app/agent/models.yaml (the app reads its model id from
# LLM_MODEL, so it needs no preset). USD per 1M tokens, list price of OpenRouter; `cache_read` = price of an input
# token read from the provider's prompt cache. Source: https://openrouter.ai/api/v1/models, read 2026-11-27
# (fields pricing.prompt, pricing.completion, pricing.input_cache_read). The billed cost of the run
# open_qwen38_27b_all_2026-11-27 (provider usage counter) equals these prices × its token counts.
# Snapshot of the API answer for these models: docs/data/openrouter_prices_2026-11-27.json.
PRICE_SRC = ("https://openrouter.ai/api/v1/models, прочитано 27.11.2026, копия ответа: "
             "docs/data/openrouter_prices_2026-11-27.json")
TOOL_PRESETS = {
    "qwen3.8-27b": {"provider": "openrouter", "model": "qwen/qwen3.8-27b", "price_in": 0.06, "price_out": 1.96,
                    "cache_read": 0.059, "currency": "USD", "open_weights": True, "licence": "Apache-2.0",
                    "source": PRICE_SRC},
    "deepseek-v4.1-flash": {"provider": "openrouter", "model": "deepseek/deepseek-v4.1-flash", "price_in": 0.14,
                            "price_out": 0.42, "cache_read": 0.0042, "currency": "USD", "open_weights": True,
                            "licence": "MIT", "source": PRICE_SRC},
    "gemma-4-31b": {"provider": "openrouter", "model": "google/gemma-4-31b-it", "price_in": 0.20, "price_out": 0.40,
                    "currency": "USD", "open_weights": True, "licence": "Apache-2.0", "source": PRICE_SRC},
}


# ---------- data ----------

def load_models(path: Path) -> dict:
    return yaml.safe_load(path.read_text())


def preset_for(models: dict, model_id: str) -> tuple[str, dict]:
    for name, p in models["presets"].items():
        if p["model"] == model_id:
            return name, p
    for name, p in TOOL_PRESETS.items():
        if p["model"] == model_id:
            return name, p
    raise SystemExit(f"model {model_id!r} from the run is not in models.yaml nor in TOOL_PRESETS")


def cache_factor(preset: dict) -> float:
    """Price of a cached input token / list input price: the preset's own `cache_read`, else CACHE_READ_FACTOR."""
    if preset.get("cache_read") is not None and preset.get("price_in"):
        return round(float(preset["cache_read"]) / float(preset["price_in"]), 4)
    return CACHE_READ_FACTOR


def dialog_usage(jsonl: Path) -> tuple[dict[str, dict], float | None]:
    """Sum `done.usage` per dialog id (last record of each case); also the share of dialogs with a КП."""
    per: dict[str, dict] = {}
    recs = runs.load_cases(jsonl)
    kp = 0
    for rec in recs:
        kp += bool(((rec.get("result") or {}).get("observed") or {}).get("kp"))
        for t in rec.get("transcript") or []:
            d = t.get("done") or {}
            if not d.get("dialog_id"):
                continue
            u = per.setdefault(d["dialog_id"], {"calls": 0, "tokens_in": 0, "tokens_out": 0, "cost_rub": 0.0})
            for k in u:
                u[k] += (d.get("usage") or {}).get(k, 0) or 0
    return per, (kp / len(recs) if recs else None)


STEP_NAMES = {"tool": "Выбор инструментов (поиск, варианты, цена, КП, передача)",
              "final": "Финальный ответ (JSON для проверки кодом)",
              "check": "Ответ, отклонённый проверкой (повтор)"}


def summary_path(run: dict) -> Path | None:
    """eval/summaries/<stem of the run JSONL>.json for a run summary, or None if the run names no JSONL."""
    j = run.get("jsonl")
    return ROOT / "eval" / "summaries" / f"{Path(j).stem}.json" if j else None


def load_summary(path: Path) -> dict:
    s = json.loads(path.read_text())
    if s.get("schema") != 1:
        raise SystemExit(f"{path}: unknown summary schema {s.get('schema')!r}")
    return s


def real_from_summary(s: dict) -> dict | None:
    """The real-request outcomes of a summary, with the share and the Wilson interval (same as runs.real_outcomes)."""
    r = s.get("real")
    if not r or not r.get("n"):
        return None
    lo, hi = runs.wilson(r["closed"], r["n"])
    return {**r, "closed_share": r["closed"] / r["n"], "ci_low": lo, "ci_high": hi}


def split_from_summary(run: dict, s: dict | None) -> tuple[list[dict], str] | None:
    sp = (s or {}).get("step_split")
    if not sp:
        return None
    rows = [{"step": STEP_NAMES[k], **v} for k, v in sp["rows"].items() if v["calls"] > 0]
    tot = run["totals"]
    if (sum(r["calls"] for r in rows), sum(r["tokens_in"] for r in rows)) != (tot["llm_calls"], tot["tokens_in"]):
        return None
    return rows, (f"split: summary {s['id']}, {sp['dialogs_with_tool_steps']} of {sp['dialogs']} dialogs have tool "
                  f"steps; dialogs with no tool step count fully as final answers")


def split_rows(run: dict, per: dict[str, dict] | None, db: Path | None) -> tuple[list[dict], str]:
    """Rows (totals over all dialogs of the run) for the sheet, and a note on how they were made."""
    tot = run["totals"]
    total_row = [{"step": "Все вызовы модели за диалог (сумма)", "calls": tot["llm_calls"],
                  "tokens_in": tot["tokens_in"], "tokens_out": tot["tokens_out"], "cost_rub": tot["cost_rub"]}]
    if not per or not db or not db.exists():
        return total_row, "split: no step log, one row with the totals"
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    ids = list(per)
    q = ",".join("?" * len(ids))
    rows = con.execute(
        f"SELECT dialog_id, tool, tokens_in, tokens_out, cost_rub FROM steps "
        f"WHERE dialog_id IN ({q}) AND tokens_in > 0", ids).fetchall()
    con.close()
    tools = defaultdict(lambda: {"calls": 0, "tokens_in": 0, "tokens_out": 0, "cost_rub": 0.0})
    check = defaultdict(lambda: {"calls": 0, "tokens_in": 0, "tokens_out": 0, "cost_rub": 0.0})
    for did, tool, tin, tout, cost in rows:
        b = check[did] if tool == "checker" else tools[did]
        b["calls"] += 1
        b["tokens_in"] += tin
        b["tokens_out"] += tout or 0
        b["cost_rub"] += cost or 0.0
    covered = sum(1 for d in per if d in tools or d in check)
    agg = {k: {"calls": 0, "tokens_in": 0, "tokens_out": 0, "cost_rub": 0.0} for k in ("tool", "final", "check")}
    for did, u in per.items():
        rest = {k: u[k] - tools[did][k] - check[did][k] for k in u}
        if rest["calls"] < 0 or rest["tokens_in"] < 0:
            return total_row, f"split: step log does not match dialog {did}, one row with the totals"
        for k in u:
            agg["tool"][k] += tools[did][k]
            agg["check"][k] += check[did][k]
            agg["final"][k] += rest[k]
    s = {k: sum(agg[r][k] for r in agg) for k in ("calls", "tokens_in", "tokens_out")}
    if (s["calls"], s["tokens_in"], s["tokens_out"]) != (tot["llm_calls"], tot["tokens_in"], tot["tokens_out"]):
        return total_row, "split: run JSONL totals differ from the run summary, one row with the totals"
    out = [{"step": STEP_NAMES[k], **agg[k]} for k in ("tool", "final", "check")]
    out = [r for r in out if r["calls"] > 0]
    return out, (f"split: steps table of {db.name}, {covered} of {len(per)} dialogs have tool steps; "
                 f"dialogs with no tool step count fully as final answers")


def alt_runs(loads: tuple[int, ...], own: tuple[float, float, float] = (OWN_HW_RUB_MONTH, OWN_IDLE_RUB_MONTH,
                                                                        OWN_RUB_PER_DIALOG)) -> list[dict]:
    """The other measured contours, from their summaries in eval/summaries/ (in git). A missing summary stops the tool."""
    out = []
    for a in ALT_RUNS:
        p = ROOT / a["summary"]
        if not p.exists():
            raise SystemExit(f"{a['summary']} not found: build it with tools/summarize_run.py (see its USAGE)")
        s = load_summary(p)
        r = {"cost_rub": s["per_dialog"]["cost_rub_mean"]}
        real = real_from_summary(s)
        if a["cost"] == "own":
            # cards by the queue estimate (gpus_needed): one card at A and B, more at C
            ncard = {L: gpus_needed(L, s["per_dialog"]["llm_calls_mean"])["n"] for L in loads}
            month = {L: ncard[L] * (own[0] + own[1]) + own[2] * L for L in loads}
            rub = {L: month[L] / L for L in loads}
        else:
            rub = {L: r["cost_rub"] for L in loads}
            month = {L: r["cost_rub"] * L for L in loads}
        out.append({**a, "ref": bool(a.get("ref")), "model": s.get("model"), "commit": s.get("commit"),
                    "date": s.get("date"),
                    "n": s["n_dialogs"], "passed": s["passed"], "facts": s.get("facts") or {},
                    "p50": s["time_s"]["answer_p50"], "p90": s["time_s"]["answer_p90"], "rub": rub, "month": month,
                    "tokens_in": s["per_dialog"]["tokens_in_mean"], "real": real,
                    "calls": s["per_dialog"]["llm_calls_mean"], "turns": s["per_dialog"]["turns_mean"],
                    "turn_calls": s.get("turns_by_model_calls"), "n_turns": s["time_s"].get("n_turns")})
    return out


# ---------- money ----------

def compute(run: dict, models: dict, usd_rub: float, *, eval_usd_rub: float | None = None,
            per: dict | None = None, kp_share: float | None = None, db: Path | None = None,
            extra: list[dict] | None = None, server_rub: float = SERVER_RUB_MONTH,
            skip: tuple[str, ...] = (), real: dict | None = None,
            loads: tuple[int, ...] = LOADS, days_month: float = DAYS_MONTH,
            split: tuple[list[dict], str] | None = None, tokens_cached: int | None = None) -> dict:
    n = run["n_dialogs"]
    name, preset = preset_for(models, run["model"])
    eval_rate = eval_usd_rub or run.get("usd_rub") or env_usd_rub() or models.get("usd_rub_default", 80.0)
    cur = preset["currency"]
    to_cur = (1 / eval_rate) if cur == "USD" else 1.0          # eval RUB -> preset currency
    to_rub = usd_rub if cur == "USD" else 1.0                   # preset currency -> RUB at the given rate
    tot = run["totals"]
    pin, pout = float(preset["price_in"]), float(preset["price_out"])
    billed = tot["cost_rub"] * to_cur
    eff_in = (billed - tot["tokens_out"] * pout / 1e6) / tot["tokens_in"] * 1e6
    cf = cache_factor(preset)
    implied_cache = max(0.0, min(1.0, (1 - eff_in / pin) / (1 - cf))) if pin and cf < 1 else 0.0

    rows, note = split or split_rows(run, per, db)
    sheet = []
    for r in rows:
        sheet.append({"step": r["step"], "model": run["model"], "calls": r["calls"] / n,
                      "tokens_in": r["tokens_in"] / r["calls"], "tokens_out": r["tokens_out"] / r["calls"],
                      "price_in": eff_in, "price_out": pout, "currency": cur,
                      "measured_rub": r["cost_rub"] * to_cur * to_rub / n})
    cache_rows = bool(tokens_cached) and len(rows) == 1 and 0 < tokens_cached <= tot["tokens_in"]
    if cache_rows:
        calls = tot["llm_calls"]
        # The agent steps of one call are not measured apart (no step_split), so one row holds both steps by name.
        sheet = [{"step": (f"Цикл агента: выбор инструментов (поиск, варианты, цена, КП, передача) и финальный "
                           f"ответ JSON для проверки кодом; {fmt(calls / n, 2)} вызова на диалог; новые токены входа "
                           f"и выход (прайс)"), "model": run["model"],
                  "calls": calls / n, "tokens_in": (tot["tokens_in"] - tokens_cached) / calls,
                  "tokens_out": tot["tokens_out"] / calls, "price_in": pin, "price_out": pout, "currency": cur},
                 {"step": (f"Те же вызовы цикла агента: вход из кэша промпта, {fmt(tokens_cached / tot['tokens_in'] * 100, 0)} % "
                           f"токенов входа (цена = {fmt(cf, 4).rstrip('0').rstrip(',')} × прайс)"),
                  "model": run["model"], "calls": calls / n, "tokens_in": tokens_cached / calls, "tokens_out": 0,
                  "price_in": pin * cf, "price_out": pout, "currency": cur,
                  "price_in_formula": f"=F9*{cf}"}]
        note += f"; cache rows: {tokens_cached} of {tot['tokens_in']} input tokens from the prompt cache"
    sheet_rub = sum(row_rub(s, usd_rub) for s in sheet)
    measured_rub = run["per_dialog"]["cost_rub_mean"] * to_cur * to_rub
    list_rub = (tot["tokens_in"] * pin + tot["tokens_out"] * pout) / 1e6 / n * to_rub

    tin_d, tout_d = tot["tokens_in"] / n, tot["tokens_out"] / n
    # models with their own eval run (rows of sections G and the model choice): not repeated in the price table
    measured = {name, *(p for p, v in models["presets"].items()
                        if v.get("model") in ("GigaChat-2-Max", "anthropic/claude-haiku-5.5"))}
    table = [{"name": f"{name} без кэша", "model": run["model"], "price_in": pin, "price_out": pout,
              "currency": cur, "rub": list_rub, "status": "прайс без кэша промпта, те же токены",
              "open": bool(preset.get("open_weights"))}]
    for pname, p in models["presets"].items():
        if pname in measured or pname in skip or not (p["price_in"] or p["price_out"]):
            continue
        table.append({**_alt(pname, p, tin_d, tout_d, usd_rub,
                             "по прайсу; короткий сценарий из 5-6 реплик, на eval не прогонялась" if p.get("tested")
                             else "по прайсу; на eval не прогонялась"), "open": bool(p.get("open_weights"))})
    for e in extra or []:
        table.append({**_alt(e["name"], e, tin_d, tout_d, usd_rub, "по прайсу; на eval не прогонялась"),
                      "open": False})
    for t in table:
        t["month"] = {L: t["rub"] * L for L in loads}

    if real and real.get("n"):
        closed, basis = real["closed_share"], "real"
    else:
        closed, basis = run.get("closed_without_manager_share") or 0.0, "all"
        real = None
    return {
        "unit": "1 диалог клиента",
        "date": run["date"], "commit": run.get("commit"), "model": run["model"], "preset": name,
        "n_dialogs": n, "passed": run.get("passed"), "usd_rub": usd_rub, "eval_usd_rub": eval_rate,
        "closed_share": closed, "closed_basis": basis, "real": real,
        "closed_all": run.get("closed_without_manager_share"), "kp_share": kp_share,
        "pass_rate": run.get("pass_rate"), "facts": run.get("facts") or {},
        "tokens_in_per_dialog": tin_d, "tokens_out_per_dialog": tout_d,
        "calls_per_dialog": tot["llm_calls"] / n, "turns_per_dialog": run["per_dialog"].get("turns_mean"),
        "cost_p90_rub": run["per_dialog"].get("cost_rub_p90", 0) * to_cur * to_rub,
        "price_in_list": pin, "price_out_list": pout, "price_in_effective": eff_in,
        "price_source": preset.get("source") or "openrouter.ai/api/v1/models, прочитано 26.11.2026",
        "cache_factor": cf, "open_weights": bool(preset.get("open_weights")), "licence": preset.get("licence"),
        "implied_cache_share": implied_cache, "cache_rows": cache_rows,
        "cached_share": (tokens_cached / tot["tokens_in"]) if tokens_cached else None,
        "sheet": sheet, "split_note": note,
        "sheet_rub": sheet_rub, "measured_rub": measured_rub, "list_rub": list_rub,
        "check_ok": abs(sheet_rub - measured_rub) <= CHECK_LIMIT * measured_rub if measured_rub else sheet_rub == 0,
        "server_rub_month": server_rub, "loads": list(loads), "days_month": days_month,
        "time_s": run.get("time_s") or {},
        "server_rub_per_dialog": {L: server_rub / L for L in loads},
        "models": table, "alts": [],
    }


def env_usd_rub() -> float | None:
    """USD_RUB that the app used for cost_rub during the eval: the environment, else the project .env."""
    import os  # noqa: PLC0415
    v = os.getenv("USD_RUB")
    if not v and (ROOT / ".env").exists():
        m = re.search(r"^USD_RUB=([0-9.]+)", (ROOT / ".env").read_text(), re.M)
        v = m.group(1) if m else None
    try:
        return float(v) if v else None
    except ValueError:
        return None


def _alt(name: str, p: dict, tin: float, tout: float, usd_rub: float, status: str) -> dict:
    rate = usd_rub if p["currency"] == "USD" else 1.0
    rub = (tin * float(p["price_in"]) + tout * float(p["price_out"])) / 1e6 * rate
    return {"name": name, "model": p.get("model", name), "price_in": float(p["price_in"]),
            "price_out": float(p["price_out"]), "currency": p["currency"], "rub": rub, "status": status}


def row_rub(s: dict, usd_rub: float) -> float:
    """The template formula of column I: C*(D*F+E*G)/1e6*IF(H="$",rate,1)."""
    return s["calls"] * (s["tokens_in"] * s["price_in"] + s["tokens_out"] * s["price_out"]) / 1e6 * (
        usd_rub if s["currency"] == "USD" else 1.0)


def people_hours(kb_hours_week: float = KB_HOURS_WEEK, ops_hours_month: float = OPS_HOURS_MONTH) -> float:
    return kb_hours_week * DAYS_MONTH / 7 + ops_hours_month


def human(c: dict, *, salary=(SALARY_LOW, SALARY_HIGH), tax=EMPLOYER_TAX, hours=HOURS_MONTH, rate=None,
          minutes=(MIN_LOW, MIN_HIGH), closed=None, model_mult=1.0, model_rub=None,
          kb_hours_week=KB_HOURS_WEEK, ops_hours_month=OPS_HOURS_MONTH) -> dict:
    """Low and high scenario per load: hours and money freed, the full cost to keep the agent, the net effect.

    Saving = share closed with no manager × minutes per dialog × hourly cost. Hand-offs and КП minutes are not in
    the saving. Full cost = model + server + people (knowledge-base owner and operations, at the same hourly cost)."""
    share = max(0.0, min(1.0, c["closed_share"] if closed is None else closed))
    model_rub = (c["measured_rub"] if model_rub is None else model_rub) * model_mult
    srv = c["server_rub_month"]
    ph = people_hours(kb_hours_week, ops_hours_month)
    out = {}
    for tag, sal, mins in (("low", salary[0], minutes[0]), ("high", salary[1], minutes[1])):
        hourly = rate if rate else sal * (1 + tax) / hours
        per_dialog_human = mins / 60 * hourly
        saving_per_dialog = share * per_dialog_human
        people = ph * hourly
        res = {"hourly": hourly, "minutes": mins, "human_per_dialog": per_dialog_human,
               "saving_per_dialog": saving_per_dialog, "people_hours": ph, "people": people}
        for L in c["loads"]:
            cost = model_rub * L + srv + people
            res[L] = {"human": per_dialog_human * L, "human_hours": mins / 60 * L, "saving": saving_per_dialog * L,
                      "cost": cost, "model": model_rub * L, "hours": share * mins / 60 * L,
                      "fte": share * mins / 60 * L / hours, "fte_all": mins / 60 * L / hours,
                      "net": saving_per_dialog * L - cost, "break_even_closed": cost / (per_dialog_human * L)}
        out[tag] = res
    return out


# ---------- formatting ----------

def fmt(x: float, nd: int = 2) -> str:
    return f"{x:,.{nd}f}".replace(",", " ").replace(".", ",")


def pct(x: float | None, nd: int = 1) -> str:
    return fmt((x or 0.0) * 100, nd) + " %"


def tok(x: float) -> str:
    """Token count in short form: 252 тыс., 45,6 млн."""
    if x >= 1e6:
        return f"{fmt(x / 1e6, 1)} млн"
    if x >= 1e3:
        return f"{fmt(x / 1e3, 0)} тыс."
    return fmt(x, 0)


def _unit(x: float) -> tuple[float, str]:
    return (1e6, "млн") if abs(x) >= 1e6 else (1e3, "тыс.") if abs(x) >= 1e3 else (1.0, "")


def _short(x: float, div: float) -> str:
    v = x / div
    return fmt(v, 1) if div > 1 and abs(v) < 10 else fmt(v, 0)


def rub(x: float) -> str:
    """Rubles in short form for prose: 640 ₽, 6,6 тыс. ₽, 23 тыс. ₽, 4,1 млн ₽."""
    div, u = _unit(x)
    return f"{_short(x, div)} {u} ₽".replace("  ", " ").replace("-", "\u2212")


def rub_range(lo: float, hi: float) -> str:
    """A range in the unit of the upper end: 6,6-23 тыс. ₽, 1,2-4,1 млн ₽."""
    div, u = _unit(max(abs(lo), abs(hi)))
    if lo < 0:
        return f"{_short(lo, div)} .. {_short(hi, div)} {u} ₽".replace("  ", " ").replace("-", "\u2212")
    return f"{_short(lo, div)}-{_short(hi, div)} {u} ₽".replace("  ", " ")


def pct_range(lo: float, hi: float) -> str:
    """Interval of two shares: 50-78 %."""
    return f"{fmt(lo * 100, 0)}-{fmt(hi * 100, 0)}\u00a0%"


def share_needed(x: float) -> str:
    return "не окупается (нужно > 100 %)" if x > 1 else pct(x, 0)


def load_head(c: dict, i: int) -> str:
    name = LOAD_NAMES[i] if i < len(LOAD_NAMES) else str(i + 1)
    src = LOAD_SOURCES[i] if i < len(LOAD_SOURCES) else ""
    return f"{name}, {fmt(c['loads'][i], 0)} в месяц ({src})" if src else f"{name}, {fmt(c['loads'][i], 0)} в месяц"


def run_line(c: dict) -> str:
    return f"прогон {c['date'][:10]}, commit `{c['commit']}`, {c['n_dialogs']} диалогов, модель `{c['model']}`"


def closed_line(c: dict) -> str:
    r = c.get("real")
    if not r:
        return f"{pct(c['closed_share'])} всех диалогов eval (разбивки по реальным запросам нет)"
    return (f"{pct(r['closed_share'], 0)} на {r['n']} реальных запросах ({r['closed']} из {r['n']}; 95 % интервал "
            f"Уилсона {pct_range(r['ci_low'], r['ci_high'])})")


# ---------- xlsx ----------

def comment_lines(c: dict) -> list[str]:
    own = next((a for a in c.get("alts") or [] if a["key"] == "own"), None)
    own_txt = (f"Те же веса на своём сервере: Qwen3.8-27B на 1 RTX 3090, {own['passed']}/{own['n']} на eval (commit "
               f"{own['commit']}), около {fmt(own['month'][c['loads'][0]], 0)} ₽/мес (оборудование + электричество, "
               f"оценка), данные не покидают контур." if own else "Свой сервер: docs/MODEL_CHOICE.md.")
    lic = (f", открытые веса, {c['licence']}" if c.get("licence") else "")
    tday = " / ".join(tok(load_costs(c, L)["tin_day"] + load_costs(c, L)["tout_day"]) for L in c["loads"])
    own_txt = (f"Итог I13 {fmt(c['sheet_rub'], 3)} ₽ = прайс × токены; провайдер по счётчику usage списал "
               f"{fmt(c['measured_rub'], 3)} ₽ за диалог. Токены в день (вход + выход) при "
               f"{' / '.join(fmt(L, 0) for L in c['loads'])} диалогах в месяц: {tday}. " + own_txt)
    return [
        (f"Запрос = 1 диалог клиента (от 1-го сообщения до подбора или передачи менеджеру). Основная нагрузка: "
         f"{OWNER_REQUESTS} обращений за полгода ({ORG_SRC}), модель {rub(c['measured_rub'] * OWNER_REQUESTS)} за "
         f"полгода; карточка и слайд: масштаб. Прогон eval {c['date'][:10]}, commit {c['commit']}, "
         f"{c['n_dialogs']} диалогов, {c['model']}{lic}."),
        (f"Цены в F и G: прайс OpenRouter {fmt(c['price_in_list'], 2)} $ вход и {fmt(c['price_out_list'], 2)} $ выход "
         f"за 1 млн ({c['price_source']}). Строка 10: вход из кэша промпта, {pct(c['cached_share'], 0)} "
         f"токенов входа, цена F10 = F9 × {fmt(c['cache_factor'], 4).rstrip('0').rstrip(',')}. Токены и кэш: счётчик "
         f"usage, который API провайдера возвращает на каждый вызов, сумма по прогону. Курс: ЦБ РФ на 26.11.2026 "
         f"(cbr.ru/scripts/XML_daily.asp?date_req=26/11/2026). "
         f"Сервер 2 vCPU/4 ГБ {fmt(c['server_rub_month'], 0)} ₽/мес отдельно.") if c.get("cache_rows") else
        (f"Цена входа эффективная: {fmt(c['price_in_effective'], 4)} $ за 1 млн при замеренной доле кэша промпта "
         f"≈{c['implied_cache_share'] * 100:.0f} % (счётчик usage провайдера); по прайсу без кэша "
         f"({fmt(c['list_rub'], 2)} ₽ за диалог). Сервер 2 vCPU/4 ГБ {fmt(c['server_rub_month'], 0)} ₽/мес отдельно."),
        own_txt + " Токены в день, люди, окупаемость: docs/ECONOMICS.md.",
    ]


def fill_template(template: Path, out: Path, c: dict) -> None:
    import openpyxl  # noqa: PLC0415  (dev dependency)
    wb = openpyxl.load_workbook(template)
    ws = wb["Расчёт"]
    ws["I3"] = c["usd_rub"]
    if len(c["sheet"]) > 4:
        raise SystemExit("the template has 4 step rows")
    for i in range(9, 13):
        for col in "ABCDEFGH":
            ws[f"{col}{i}"] = None
    for i, s in enumerate(c["sheet"], start=9):
        ws[f"A{i}"] = s["step"]
        ws[f"B{i}"] = s["model"]
        ws[f"C{i}"] = round(s["calls"], 4)
        ws[f"D{i}"] = round(s["tokens_in"])
        ws[f"E{i}"] = round(s["tokens_out"])
        ws[f"F{i}"] = s.get("price_in_formula") or round(s["price_in"], 6)
        ws[f"G{i}"] = s["price_out"]
        ws[f"H{i}"] = "$" if s["currency"] == "USD" else "₽"
    for i, line in enumerate(comment_lines(c), start=17):
        ws[f"A{i}"] = line
    out.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out)


def _num(ws, ref: str) -> float:
    """Cell value as a number; a price cell may hold the cache formula `=F<row>*<factor>`."""
    v = ws[ref].value
    if isinstance(v, str):
        m = re.fullmatch(r"=F(\d+)\*([0-9.]+)", v.strip())
        if not m:
            raise SystemExit(f"{ref}: unexpected formula {v!r}")
        return float(ws[f"F{m.group(1)}"].value) * float(m.group(2))
    return float(v)


def sheet_total_from_xlsx(path: Path) -> float:
    """Evaluate the template formula on the written cells (openpyxl does not compute formulas)."""
    import openpyxl  # noqa: PLC0415
    ws = openpyxl.load_workbook(path)["Расчёт"]
    rate = ws["I3"].value
    total = 0.0
    for i in range(9, 13):
        if ws[f"C{i}"].value in (None, ""):
            continue
        s = {"calls": ws[f"C{i}"].value, "tokens_in": ws[f"D{i}"].value, "tokens_out": ws[f"E{i}"].value,
             "price_in": _num(ws, f"F{i}"), "price_out": ws[f"G{i}"].value,
             "currency": "USD" if ws[f"H{i}"].value == "$" else "RUB"}
        total += row_rub(s, rate)
    return total


def find_soffice() -> str | None:
    for cand in (shutil.which("soffice"), "/Applications/LibreOffice.app/Contents/MacOS/soffice"):
        if cand and Path(cand).exists():
            return cand
    return None


def _layout(path: Path) -> tuple:
    import openpyxl  # noqa: PLC0415
    ws = openpyxl.load_workbook(path)["Расчёт"]
    return (sorted(map(str, ws.merged_cells.ranges)), len(ws.data_validations.dataValidation),
            tuple(str(ws[f"I{i}"].value) for i in range(8, 14)), ws["C9"].fill.fgColor.rgb)


def recalc_soffice(path: Path, soffice: str) -> None:
    """Open and save the file with LibreOffice headless: formulas are computed and their values cached."""
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "in.xlsx"
        shutil.copy(path, src)
        r = subprocess.run([soffice, "--headless", "--calc", "--convert-to", "xlsx:Calc MS Excel 2007 XML",
                            "--outdir", str(Path(tmp) / "out"), str(src)], capture_output=True, text=True,
                           timeout=180)
        res = Path(tmp) / "out" / "in.xlsx"
        if r.returncode != 0 or not res.exists():
            raise RuntimeError(f"soffice failed: {r.stderr.strip()[-300:]}")
        if _layout(res) != _layout(path):
            raise RuntimeError("soffice changed formulas, merged cells, validation or fills")
        shutil.copy(res, path)


def recalc_xml(path: Path, usd_rub: float) -> None:
    """No LibreOffice: compute I8:I13 (and a formula price cell) by the template formula and write them as cached
    <v> values in the sheet XML.

    Only the <c> elements of I8..I13 and of a formula price cell change; styles, merges and validation stay byte for byte."""
    import openpyxl  # noqa: PLC0415
    ws = openpyxl.load_workbook(path)["Расчёт"]
    vals: dict[str, float | str] = {}
    total = 0.0
    for i in range(8, 13):
        if ws[f"C{i}"].value in (None, ""):
            vals[f"I{i}"] = ""
            continue
        s = {"calls": ws[f"C{i}"].value, "tokens_in": ws[f"D{i}"].value, "tokens_out": ws[f"E{i}"].value,
             "price_in": _num(ws, f"F{i}"), "price_out": ws[f"G{i}"].value,
             "currency": "USD" if ws[f"H{i}"].value == "$" else "RUB"}
        if isinstance(ws[f"F{i}"].value, str):
            vals[f"F{i}"] = s["price_in"]
        vals[f"I{i}"] = row_rub(s, usd_rub)
        if i >= 9:
            total += vals[f"I{i}"]
    vals["I13"] = total
    with zipfile.ZipFile(path) as z:
        items = {n: z.read(n) for n in z.namelist()}
    sheet = next(n for n in items if n.startswith("xl/worksheets/sheet"))
    xml = items[sheet].decode("utf-8")
    for ref, v in vals.items():
        pat = re.compile(rf'<c r="{ref}"([^>]*?)(?:/>|>(.*?)</c>)', re.S)
        m = pat.search(xml)
        if not m:
            continue
        attrs = re.sub(r'\s*t="[^"]*"', "", m.group(1))
        f = re.search(r"<f>.*?</f>", m.group(2) or "", re.S)
        fx = f.group(0) if f else ""
        cell = (f'<c r="{ref}"{attrs} t="str">{fx}<v></v></c>' if v == "" else
                f'<c r="{ref}"{attrs}>{fx}<v>{repr(float(v))}</v></c>')
        xml = xml[:m.start()] + cell + xml[m.end():]
    items[sheet] = xml.encode("utf-8")
    tmp = path.with_suffix(".tmp.xlsx")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        for n, b in items.items():
            z.writestr(n, b)
    tmp.replace(path)


def cached_total(path: Path) -> float | None:
    import openpyxl  # noqa: PLC0415
    v = openpyxl.load_workbook(path, data_only=True)["Расчёт"]["I13"].value
    return float(v) if isinstance(v, (int, float)) else None


def recalc(path: Path, usd_rub: float, how: str = "auto") -> str:
    """Cache the formula values. Returns the way used: soffice | xml | none."""
    if how == "none":
        return "none"
    soffice = find_soffice() if how in ("auto", "soffice") else None
    if soffice:
        try:
            recalc_soffice(path, soffice)
            return "soffice"
        except (RuntimeError, subprocess.SubprocessError, OSError) as e:
            if how == "soffice":
                raise SystemExit(f"LibreOffice recalculation failed: {e}") from e
            print(f"LibreOffice recalculation failed ({e}); writing the values into the XML", file=sys.stderr)
    elif how == "soffice":
        raise SystemExit("LibreOffice (soffice) not found")
    recalc_xml(path, usd_rub)
    return "xml"


# ---------- markdown ----------

def load_costs(c: dict, L: float) -> dict:
    """Model and server cost of one load per day, month and year; tokens per day."""
    days = c["days_month"]
    model_m = c["measured_rub"] * L
    srv = c["server_rub_month"]
    return {"dialogs_day": L / days, "tin_day": c["tokens_in_per_dialog"] * L / days,
            "tout_day": c["tokens_out_per_dialog"] * L / days, "model_day": model_m / days,
            "server_day": srv / days, "total_day": (model_m + srv) / days, "model_month": model_m,
            "total_month": model_m + srv, "model_year": model_m * 12, "total_year": (model_m + srv) * 12}


def cost_table_md(c: dict) -> str:
    """Price-list models that did NOT run the eval: the same tokens per dialog, list price."""
    Ls = c["loads"]
    head = " | ".join(f"₽ в месяц, {LOAD_NAMES[i]} ({fmt(L, 0)})" for i, L in enumerate(Ls))
    lines = [f"| Модель | Веса | Цена вход / выход за 1 млн | ₽ за диалог | {head} | Статус |",
             "|---|---|---|---|" + "---|" * len(Ls) + "---|"]
    for t in c["models"]:
        cur = "$" if t["currency"] == "USD" else "₽"
        months = " | ".join(fmt(t["month"][L], 0) for L in Ls)
        w = "открытые" if t.get("open") else "закрытые: на стенде нельзя"
        lines.append(f"| {t['name']} | {w} | {fmt(t['price_in'], 2)} / {fmt(t['price_out'], 2)} {cur} | "
                     f"{fmt(t['rub'], 2)} | {months} | {t['status']} |")
    lines.append("")
    lines.append(f"Токены на диалог из того же прогона: {fmt(c['tokens_in_per_dialog'], 0)} вход, "
                 f"{fmt(c['tokens_out_per_dialog'], 0)} выход; курс {fmt(c['usd_rub'], 4)} ₽/$. Это верхняя "
                 f"граница: кэш промпта не учтён. Модель с закрытыми весами правилу организатора от 27.11 не "
                 f"отвечает: её строка показывает только цену.")
    return "\n".join(lines)


def in_use(c: dict) -> list[dict]:
    """Measured runs that are a way to run the product (open weights): not the closed reference rows."""
    return [a for a in c.get("alts") or [] if not a.get("ref")]


def refs(c: dict) -> list[dict]:
    return [a for a in c.get("alts") or [] if a.get("ref")]


def _model_row(c: dict, a: dict, Ls) -> str:
    ar = a.get("real")
    ar_txt = f"{pct(ar['closed_share'], 0)} ({pct_range(ar['ci_low'], ar['ci_high'])})" if ar else "н/д"
    per = (fmt(a["rub"][Ls[0]], 2) if a["cost"] == "tokens"
           else " / ".join(fmt(a["rub"][L], 2) for L in Ls) + " (A / B / C)")
    passed = f"{a['passed']}/{a['n']}"
    if a["cost"] == "own":
        d = str(a.get("date") or "")
        passed += (f" (код {d[8:10]}.{d[5:7]}, {a['n']} диалогов; с результатом {c['passed']} из {c['n_dialogs']} "
                   f"не сравнивается)")
    return (f"| {a['label']}, {a['contour']} | {passed} | {a['facts'].get('wrong', 0)} из "
            f"{a['facts'].get('stated', 0)} | {ar_txt} | {fmt(a['p50'], 1)} / {fmt(a['p90'], 1)} с | {per} | "
            + " | ".join(fmt(a["month"][L], 0) for L in Ls)
            + f" | {(a.get('date') or '')[:10]}, `{a.get('commit') or 'н/д'}` | {a['n']} |")


def models_md(c: dict) -> str:
    """Measured runs: the stand model and the same weights on own hardware, then the closed reference models."""
    Ls = c["loads"]
    head = " | ".join(f"₽ в месяц, {LOAD_NAMES[i]}" for i in range(len(Ls)))
    hdr = [f"| Модель и где работает | Прошли проверки | Неверных фактов | Закрыто на реальных запросах (95 % интервал) "
           f"| Ответ p50 / p90 (эта модель) | ₽ за диалог | {head} | Прогон: дата, commit | Случаев eval |",
           "|---|---|---|---|---|---|" + "---|" * len(Ls) + "---|---|"]
    r = c.get("real")
    real_txt = f"{pct(r['closed_share'], 0)} ({pct_range(r['ci_low'], r['ci_high'])})" if r else "н/д"
    t = c["time_s"]
    lic = f"открытые веса, {c['licence']}, " if c.get("licence") else ""
    out = list(hdr)
    out.append(f"| {c['model'].split('/')[-1]}, {lic}облачный API (модель стенда) | {c['passed']}/{c['n_dialogs']} | "
               f"{(c['facts'] or {}).get('wrong', 0)} из {(c['facts'] or {}).get('stated', 0)} | {real_txt} | "
               f"{fmt(t.get('answer_p50', 0), 1)} / {fmt(t.get('answer_p90', 0), 1)} с | {fmt(c['measured_rub'], 2)} | "
               + " | ".join(fmt(c["measured_rub"] * L, 0) for L in Ls) + f" | {c['date'][:10]}, `{c['commit']}` | "
               f"{c['n_dialogs']} |")
    out += [_model_row(c, a, Ls) for a in in_use(c)]
    if refs(c):
        out += ["", "Для сравнения, не используются: закрытые веса, правилу организатора от 27.11 не отвечают.", ""]
        out += hdr + [_model_row(c, a, Ls) for a in refs(c)]
    out.append("")
    out.append(runs_note(c))
    gref = next((a for a in refs(c) if a["key"] == "gigachat"), None)
    out.append(f"Цена: облачный API = счётчик usage провайдера (стоимость каждого вызова в ответе API) с кэшем промпта"
               + (f"; GigaChat {gref['price']}" if gref else "") + "; свой сервер: "
               f"оборудование {fmt(OWN_HW_RUB_MONTH, 0)} ₽ и простой {fmt(OWN_IDLE_RUB_MONTH, 0)} ₽ в месяц плюс "
               f"{fmt(OWN_RUB_PER_DIALOG, 2)} ₽ электричества на диалог (оценка, docs/MODEL_CHOICE.md). Сервер "
               f"приложения {fmt(c['server_rub_month'], 0)} ₽ в месяц нужен во всех вариантах и в таблицу не входит. "
               f"«Закрыто» = карточка или ответ из базы знаний на реальных запросах; вопрос клиенту не считается. "
               f"Одна RTX 3090 безопасно ведёт 1 диалог за раз, 2 максимум (замер, docs/MODEL_CHOICE.md); число карт "
               f"при каждой нагрузке — по оценке очереди, раздел I docs/ECONOMICS.md.")
    return "\n".join(out)


def runs_note(c: dict) -> str:
    """One sentence: the rows are separate runs on separate commits; which run has fewer cases and which ones."""
    alts = c.get("alts") or []
    commits = {c["commit"], *(a.get("commit") for a in alts)}
    short = [a for a in alts if a["n"] != c["n_dialogs"]]
    txt = (f"Строки — {1 + len(alts)} отдельных прогона на {len(commits)} разных commit, а не один прогон: код агента "
           f"менялся между ними.")
    for a in short:
        txt += (f" В прогоне {a['label'].split(',')[0]} {a['n']} случаев, а не {c['n_dialogs']}: в нём нет "
                f"{c['n_dialogs'] - a['n']} случаев, которые добавили в набор позже.")
    return txt


def outcomes_md(c: dict) -> str:
    r = c.get("real")
    if not r:
        return (f"Разбивки по реальным запросам нет (в JSONL прогона нет записей suite=real). Доля без менеджера по "
                f"всем диалогам: {pct(c['closed_share'])}.")
    out = ["| Чем закончился диалог | Диалогов | Доля |", "|---|---|---|"]
    for k in runs.OUTCOMES:
        out.append(f"| {runs.OUTCOME_RU[k]} | {r['counts'][k]} | {pct(r['counts'][k] / r['n'], 0)} |")
    out.append(f"| **Закрыто без менеджера (карточка или база знаний)** | **{r['closed']}** | "
               f"**{pct(r['closed_share'], 0)}** |")
    codes = ", ".join(f"{k} {v}" for k, v in sorted(r["codes"].items(), key=lambda x: -x[1])) or "нет"
    out.append("")
    out.append(f"95 % интервал Уилсона для {r['closed']} из {r['n']}: {pct(r['ci_low'], 1)}-{pct(r['ci_high'], 1)}. "
               f"Коды передач: {codes}. Правила заказчика: нет цены, нет в каталоге, особые условия, тендер, "
               f"документы, просьба клиента. Источник: JSONL прогона, последний ответ каждого реального запроса "
               f"(`tools/runs.py`). Доля по всем {c['n_dialogs']} диалогам eval, с контрольными пробами: "
               f"{pct(c['closed_all'])}.")
    return "\n".join(out)


def _hkw(args) -> dict:
    return dict(salary=(args.salary_low, args.salary_high), tax=args.employer_tax, hours=args.hours_month,
                rate=args.rate, kb_hours_week=args.kb_hours_week, ops_hours_month=args.ops_hours_month)


def owner_md(c: dict) -> str:
    """The owner's baseline in her own arithmetic, then what the measured share frees of it."""
    closed = c["closed_share"] or 0.0
    hy_hi = OWNER_REQUESTS * OWNER_MIN / 60
    hy_lo = OWNER_REQUESTS * MIN_LOW / 60
    r = c.get("real")
    ci = (f" С учётом интервала доли ({pct_range(r['ci_low'], r['ci_high'])}): "
          f"{fmt(hy_lo * r['ci_low'], 0)}-{fmt(hy_hi * r['ci_high'], 0)} часов за полгода.") if r else ""
    return (f"База заказчика (кик-офф 26.11.2026; «500 обращений за полгода» подтверждено, {ORG_SRC}): «ответ на "
            f"каждый вопрос занимает порядка 30 минут у менеджера… "
            f"сокращаем 500 умножить на 30». {OWNER_REQUESTS} запросов × {OWNER_MIN:.0f} минут = {fmt(hy_hi, 0)} часов "
            f"за полгода, около {fmt(hy_hi / 6, 0)} часов в месяц. Карточка задачи даёт 15-30 минут на диалог: "
            f"{fmt(hy_lo, 0)}-{fmt(hy_hi, 0)} часов за полгода. Агент закрывает без менеджера {pct(closed, 0)} "
            f"реальных запросов, значит освобождает {fmt(hy_lo * closed, 0)}-{fmt(hy_hi * closed, 0)} часов за полгода "
            f"(низкий: 15 минут, высокий: 30 минут).{ci}")


def loads_md(c: dict, args) -> str:
    """Three loads side by side: tokens and money per day, month, year; hours, full cost and net effect."""
    h = human(c, **_hkw(args))
    Ls = c["loads"]
    k = {L: load_costs(c, L) for L in Ls}
    lo, hi = h["low"], h["high"]
    rows = [
        ("Диалогов в месяц / в день", lambda L: f"{fmt(L, 0)} / {fmt(k[L]['dialogs_day'], 1)}"),
        ("Токены модели в день, вход / выход", lambda L: f"{tok(k[L]['tin_day'])} / {tok(k[L]['tout_day'])}"),
        ("Модель, ₽ в день", lambda L: fmt(k[L]["model_day"], 2)),
        ("Модель + сервер, ₽ в день", lambda L: fmt(k[L]["total_day"], 0)),
        ("Модель + сервер, ₽ в месяц / в год", lambda L: f"{fmt(k[L]['total_month'], 0)} / "
                                                        f"{fmt(k[L]['total_year'], 0)}"),
        (f"Люди: база знаний и сопровождение, {fmt(lo['people_hours'], 1)} ч в месяц, ₽",
         lambda L: rub_range(lo["people"], hi["people"])),
        ("**Полная стоимость агента в месяц** (модель + сервер + люди)",
         lambda L: "**" + rub_range(lo[L]["cost"], hi[L]["cost"]) + "**"),
        ("Полная стоимость в год", lambda L: rub_range(lo[L]["cost"] * 12, hi[L]["cost"] * 12)),
        ("Часы менеджеров на эти диалоги без агента, в месяц",
         lambda L: f"{fmt(lo[L]['human_hours'], 0)}-{fmt(hi[L]['human_hours'], 0)}"),
        (f"Часы, которые освобождает агент ({pct(c['closed_share'], 0)} × 15-30 мин), в месяц",
         lambda L: f"{fmt(lo[L]['hours'], 0)}-{fmt(hi[L]['hours'], 0)}"),
        ("Условная стоимость освобождённых часов в месяц (время менеджеров, не деньги бюджета)",
         lambda L: rub_range(lo[L]["saving"], hi[L]["saving"])),
        ("**Чистый эффект в месяц** (условная стоимость часов − полная стоимость; не экономия бюджета), низкий / высокий",
         lambda L: f"**{rub(lo[L]['net'])} / {rub(hi[L]['net'])}**"),
    ]
    out = ["| | " + " | ".join(load_head(c, i) for i in range(len(Ls))) + " |",
           "|---|" + "---|" * len(Ls)]
    for label, f in rows:
        out.append(f"| {label} | " + " | ".join(f(L) for L in Ls) + " |")
    t = c.get("time_s") or {}
    out.append("")
    out.append(f"Токены = токены на диалог из прогона ({fmt(c['tokens_in_per_dialog'], 0)} вход, "
               f"{fmt(c['tokens_out_per_dialog'], 0)} выход) × диалогов в день, месяц = {c['days_month']:.0f} дней. "
               f"Модель = счётчик usage провайдера, {fmt(c['measured_rub'], 2)} ₽ за диалог. Сервер "
               f"{fmt(c['server_rub_month'], 0)} ₽ в месяц при всех нагрузках. Час человека с взносами "
               f"{fmt(lo['hourly'], 0)}-{fmt(hi['hourly'], 0)} ₽: наше допущение. Низкий сценарий: 15 минут и нижняя "
               f"ставка, высокий: 30 минут и верхняя.")
    if t.get("first_work_event_p50") is not None and t.get("answer_p50") is not None:
        out.append("")
        alt_t = "; ".join(f"{a['label'].split(',')[0]} на своём сервере: p50 {fmt(a['p50'], 1)} с, p90 "
                          f"{fmt(a['p90'], 1)} с" for a in in_use(c))
        out.append(f"Скорость модели стенда ({c['model'].split('/')[-1]} через облачный API): первый шаг агента виден "
                   f"клиенту через {fmt(t['first_work_event_p50'], 1)} с (p50), "
                   f"полный ответ через {fmt(t['answer_p50'], 1)} с (p50), {fmt(t.get('answer_p90', 0), 1)} с (p90). "
                   + (f"Те же веса: {alt_t}. " if alt_t else "") +
                   f"Сейчас менеджер отвечает в чате примерно через 2 минуты (кик-офф 26.11.2026). Колонка A — "
                   f"основной случай, B и C — масштаб.")
    return "\n".join(out)


def half_year(c: dict) -> dict:
    """Model cost of the primary case: OWNER_REQUESTS dialogs per half-year, default model and the measured contours."""
    out = {"default": c["measured_rub"] * OWNER_REQUESTS}
    for a in c.get("alts") or []:
        out[a["key"]] = a["rub"][c["loads"][0]] * OWNER_REQUESTS if a["cost"] == "tokens" else a["month"][c["loads"][0]] * 6
    return out


def headline_md(c: dict) -> str:
    """The primary case in words: model cost per half-year against the organizer's «5-7 тыс на полгода — OK»."""
    hy = half_year(c)
    lo_ok, hi_ok = ORG_MODEL_OK_HALF_YEAR
    alts = {a["key"]: a for a in c.get("alts") or []}
    o = alts.get("own")
    t = c.get("time_s") or {}
    parts = [f"Нагрузка: {OWNER_REQUESTS} обращений за полгода, около {fmt(c['loads'][0], 0)} в месяц ({ORG_SRC}). "
             f"Модель стенда {c['model'].split('/')[-1]} (открытые веса) через облачный API стоит "
             f"{fmt(c['measured_rub'], 2)} ₽ за диалог (счётчик usage провайдера), то есть "
             f"{rub(hy['default'])} за полгода. Организатор на вопрос участника о цене модели ответил «5-7 тыс на "
             f"полгода — OK» ({ORG_SRC}); наш расход в {fmt(lo_ok / hy['default'], 0)} раз ниже нижней границы."]
    if o:
        parts.append(f"Те же веса на одной своей RTX 3090: около {rub(hy['own'])} за полгода (оборудование и "
                     f"электричество, оценка); при такой нагрузке это дороже облачного API и нужно, когда данные не "
                     f"должны уходить из контура заказчика.")
    parts.append(f"Сервер приложения {rub(c['server_rub_month'])} в месяц нужен при любой модели и сюда не входит.")
    speed = (f" (сейчас менеджер отвечает примерно через 2 минуты, агент: полный ответ за "
             f"{fmt(t['answer_p50'], 0)} с, p50)") if t.get("answer_p50") else ""
    parts.append(f"Вывод: при этой нагрузке цена модели не решает. Решают точность ответа, скорость{speed} и минуты "
                 f"менеджера. Сравнение более дешёвых моделей ниже (таблицы G и H) нужно для нагрузок B и C.")
    return " ".join(parts)


STAND_PROBES = ROOT / "docs" / "data" / "stand_probes_2026-11-27.json"
REPLAY_SUMMARY = ROOT / "eval" / "replay_summary.json"


def live_cost() -> dict | None:
    """The observed cost of live dialogs on the stand (block live_cost of docs/data/stand_probes_*.json)."""
    if not STAND_PROBES.exists():
        return None
    return json.loads(STAND_PROBES.read_text(encoding="utf-8")).get("live_cost")


def replay_closed_first() -> float | None:
    """Share of the 495 historical requests closed by the first answer (eval/replay_summary.json)."""
    if not REPLAY_SUMMARY.exists():
        return None
    return json.loads(REPLAY_SUMMARY.read_text(encoding="utf-8")).get("closed_first_turn_share")


def live_cost_row(c: dict, args) -> tuple[str, str] | None:
    """Row of the cost table (section A): a live dialog of several turns against the eval mean."""
    lc = live_cost()
    if not lc:
        return None
    sm = (json.loads(STAND_PROBES.read_text(encoding="utf-8")).get("stand_model") or "").split("/")[-1]
    if sm and sm != c["model"].split("/")[-1]:
        return (f"Живой диалог на стенде, прежняя модель {sm}, для сравнения (" + lc["label"] + ")",
                f"{fmt(lc['default_model_rub_per_dialog_low'], 2)}-{fmt(lc['default_model_rub_per_dialog_high'], 2)} ₽ "
                f"за диалог ({lc['default_model_what']}). Стенд работал на {sm} до 27.11; на {c['model'].split('/')[-1]} "
                f"живые диалоги ещё не набраны в серию.")
    return ("Живой диалог из нескольких реплик на стенде (" + lc["label"] + ")",
            f"{fmt(lc['default_model_rub_per_dialog_low'], 2)}-{fmt(lc['default_model_rub_per_dialog_high'], 2)} ₽ за диалог "
            f"({lc['default_model_what']}). {lc['note'][0].upper()}{lc['note'][1:]}.")


def breakeven_vs_measured_md(c: dict, args) -> str:
    """Break-even shares per load next to the measured shares, each with the definition of the table «Что значит закрыто»."""
    Ls = c["loads"]
    h = human(c, **_hkw(args))
    r = c.get("real")
    first = replay_closed_first()
    meas = [("закрыто первым ответом на 495 обращениях", first)] if first is not None else []
    if r:
        meas.insert(0, ("закрыто на 40 реальных запросах eval", r["closed_share"]))
    out = ["\nСравнение с замером (определения: таблица «Что значит „закрыто“» в README):", ""]
    out.append("| Нагрузка | Нужная доля закрытых: низкий / высокий сценарий | " + " | ".join(m[0] for m in meas) + " |")
    out.append("|---|---|" + "---|" * len(meas))
    for i, L in enumerate(Ls):
        need = f"{share_needed(h['low'][L]['break_even_closed'])} / {share_needed(h['high'][L]['break_even_closed'])}"
        out.append(f"| {load_head(c, i)} | {need} | " + " | ".join(pct(m[1], 0) for m in meas) + " |")
    out.append("")
    out.append("Результат — освобождённое время менеджеров и скорость ответа, а не экономия денег бюджета. Менеджеры ведут "
               "и почту, поэтому при основной нагрузке A (500 обращений за полгода) освобождённое время не уменьшает штат "
               "и не снимает расходы: в этой нагрузке агент нужен ради скорости. Деньгами он окупается только при "
               "нагрузках, где часы освобождаются в количестве штатных единиц (B и C).")
    return "\n".join(out)


def economics_md(c: dict, args) -> str:
    Ls = c["loads"]
    kw = _hkw(args)
    h = human(c, **kw)
    lo, hi = h["low"], h["high"]
    t = c.get("time_s") or {}
    r = c.get("real")
    s = ["### Основной случай: 500 обращений за полгода\n", headline_md(c), "\n### A. Единица и прогон\n",
         "| Показатель | Значение |\n|---|---|"]
    for key, v in [("Единица", "1 диалог клиента, от первого сообщения до подбора или передачи менеджеру"),
                   ("Прогон", f"{c['date'][:10]}, commit `{c['commit']}`, {c['n_dialogs']} диалогов "
                              f"({c['passed']} прошли все проверки кодом)"),
                   ("Модель", c["model"]),
                   ("Реплик клиента / вызовов модели на диалог",
                    f"{fmt(c['turns_per_dialog'] or 0, 2)} / {fmt(c['calls_per_dialog'], 2)}"),
                   ("Токены на диалог, вход / выход",
                    f"{fmt(c['tokens_in_per_dialog'], 0)} / {fmt(c['tokens_out_per_dialog'], 0)}"),
                   ("Модель на диалог, среднее / p90 (счётчик usage провайдера, с кэшем)",
                    f"{fmt(c['measured_rub'], 2)} ₽ / {fmt(c['cost_p90_rub'], 2)} ₽"),
                   ("То же по прайсу без кэша (расчёт)", f"{fmt(c['list_rub'], 2)} ₽"),
                   ("Факты в ответах: названо / неверно / выдумано",
                    f"{c['facts'].get('stated', 0)} / {c['facts'].get('wrong', 0)} / {c['facts'].get('invented', 0)}"),
                   ("Первый шаг виден клиенту, p50",
                    f"{fmt(t['first_work_event_p50'], 1)} с" if "first_work_event_p50" in t else "н/д"),
                   ("Полный ответ на реплику, p50 / p90",
                    f"{fmt(t['answer_p50'], 1)} с / {fmt(t.get('answer_p90', 0), 1)} с" if "answer_p50" in t else "н/д"),
                   ("Доля диалогов с черновиком КП (в экономию не входит)", pct(c["kp_share"])),
                   ("Курс", f"{fmt(c['usd_rub'], 4)} ₽ за 1 $")]:
        s.append(f"| {key} | {v} |")
        if key.startswith("То же по прайсу") and live_cost_row(c, args):
            s.append("| {} | {} |".format(*live_cost_row(c, args)))
    s.append("\n### B. Доля без менеджера: только реальные запросы клиентов\n")
    s.append(outcomes_md(c))
    s.append("\n### C. Три нагрузки: токены, деньги, люди, эффект\n")
    s.append(loads_md(c, args))
    s.append("\n### D. База заказчика и минуты менеджера\n")
    s.append(owner_md(c))
    C = Ls[-1]
    s.append(f"\nМенеджеры сейчас ведут не только чат, но и почту и другие задачи ({ORG_SRC}). Поэтому экономию "
             f"мы считаем в минутах менеджера на диалог и в скорости ответа, а не в людях: агент не заменяет "
             f"команду {TEAM[0]}-{TEAM[1]} человек. Нагрузка C ({fmt(C, 0)} диалогов в месяц) — масштаб слайда, не "
             f"текущий поток: при ней без агента нужно {fmt(lo[C]['human_hours'], 0)}-{fmt(hi[C]['human_hours'], 0)} "
             f"часов людей в месяц, агент освобождает {fmt(lo[C]['hours'], 0)}-{fmt(hi[C]['hours'], 0)} из них.")
    s.append("\n### E. Точка окупаемости: какая доля закрытых нужна\n")
    s.append("| Сценарий | " + " | ".join(load_head(c, i) for i in range(len(Ls))) + " |")
    s.append("|---|" + "---|" * len(Ls))
    for tag, label in (("low", "Низкий (15 мин, нижняя ставка)"), ("high", "Высокий (30 мин, верхняя ставка)")):
        s.append(f"| {label} | " + " | ".join(share_needed(h[tag][L]["break_even_closed"]) for L in Ls) + " |")
    meas = (f"{pct(r['closed_share'], 0)}, интервал {pct_range(r['ci_low'], r['ci_high'])}" if r
            else pct(c["closed_share"], 0))
    s.append("| **Замер** | " + " | ".join(f"**{meas}**" for _ in Ls) + " |")
    s.append("\nДоля, при которой стоимость освобождённых часов равна полной стоимости агента (модель + сервер + люди).")
    s.append(breakeven_vs_measured_md(c, args))
    s.append("\n### F. Чувствительность: чистый эффект в месяц, низкий / высокий\n")
    s.append("| Изменение | ₽ за диалог (модель) | " + " | ".join(load_head(c, i) for i in range(len(Ls))) + " |")
    s.append("|---|---|" + "---|" * len(Ls))
    cases = [("База (замер)", {}, c["measured_rub"]),
             ("Цена модели ×3", {"model_mult": 3.0}, c["measured_rub"] * 3),
             ("Кэш промпта выключен (прайс)", {"model_rub": c["list_rub"]}, c["list_rub"]),
             ("Диалоги вдвое длиннее (токены ×2)", {"model_mult": 2.0}, c["measured_rub"] * 2)]
    if r:
        cases.append((f"Доля закрытых на нижней границе интервала ({pct(r['ci_low'], 0)})", {"closed": r["ci_low"]},
                      c["measured_rub"]))
    for label, extra, mr in cases:
        x = human(c, **kw, **extra)
        s.append(f"| {label} | {fmt(mr, 2)} ₽ | "
                 + " | ".join(f"{rub(x['low'][L]['net'])} / {rub(x['high'][L]['net'])}" for L in Ls) + " |")
    s.append("\n### G. Модели с замером на eval: модель стенда, те же веса на своём сервере, закрытые для сравнения\n")
    s.append(models_md(c))
    s.append("\n### H. Другие модели по прайсу (на eval не прогонялись)\n")
    s.append(cost_table_md(c))
    s.append("\n### I. Где работает модель стенда: облачный API или свой сервер, три нагрузки\n")
    s.append(rf_md(c, args))
    s.append(f"\nКоманда: `make docs`. Своя ставка заказчика: `uv run python tools/cost_sheet.py --usd-rub "
             f"{c['usd_rub']} --rate <₽ в час с взносами> --economics`.")
    return "\n".join(s)


# ---------- contours that keep the data in Russia ----------

def gpus_needed(L: float, calls_per_dialog: float, days: float = DAYS_MONTH) -> dict:
    """Queue estimate for the own contour: GPUs so that the busiest hour loads each GPU to at most RHO_TARGET."""
    service = calls_per_dialog * GPU_S_PER_CALL                     # GPU seconds per dialog
    per_hour = L / days / WORK_HOURS_DAY * PEAK_FACTOR              # dialogs in the busiest hour
    load = per_hour * service / 3600                                # GPU-hours per hour (Erlang)
    n = max(1, -(-load // RHO_TARGET)) if load > 0 else 1
    n = int(n)
    return {"service_s": service, "per_hour": per_hour, "load": load, "n": n, "rho": load / n}


def contours(c: dict, args) -> list[dict]:
    """Four ways to run the model, each with its measured closed share and its monthly model cost per load."""
    alts = {a["key"]: a for a in c.get("alts") or []}
    Ls = c["loads"]
    out = [{"key": "default", "label": f"{c['model'].split('/')[-1]}, облачный API (стенд)", "real": c.get("real"),
            "per_dialog": {L: c["measured_rub"] for L in Ls}, "month": {L: c["measured_rub"] * L for L in Ls},
            "p50": (c.get("time_s") or {}).get("answer_p50"), "p90": (c.get("time_s") or {}).get("answer_p90"),
            "note": "счётчик usage провайдера, с кэшем промпта"}]
    o = alts.get("own")
    if o:
        q = {L: gpus_needed(L, o["calls"], c["days_month"]) for L in Ls}
        hw = {L: q[L]["n"] * (OWN_HW_RUB_MONTH + OWN_IDLE_RUB_MONTH) + OWN_RUB_PER_DIALOG * L for L in Ls}
        rent = {L: q[L]["n"] * GPU_RENT_RUB_MONTH for L in Ls}
        base = {"real": o.get("real"), "p50": o["p50"], "p90": o["p90"], "gpus": q}
        out.append({"key": "own_hw", "label": "Qwen3.8-27B, своя RTX 3090, амортизация", **base,
                    "per_dialog": {L: hw[L] / L for L in Ls}, "month": hw,
                    "note": "карта и доля сервера 150 000 ₽ / 36 мес + простой 650 ₽ + 0,03 ₽ на диалог (оценка)"})
        out.append({"key": "own_rent", "label": "Qwen3.8-27B, аренда GPU в облаке РФ", **base,
                    "per_dialog": {L: rent[L] / L for L in Ls}, "month": rent,
                    "note": "аренда 1 × RTX 3090 в РФ, прайс; электричество внутри"})
    h = human(c, **_hkw(args))
    for x in out:
        share = (x["real"] or {}).get("closed_share", 0.0)
        x["share"] = share
        for tag in ("low", "high"):
            hh = h[tag]
            res = {}
            for L in Ls:
                full = x["month"][L] + c["server_rub_month"] + hh["people"]
                hours = share * hh["minutes"] / 60 * L
                saving = hours * hh["hourly"]
                res[L] = {"full": full, "hours": hours, "saving": saving, "net": saving - full,
                          "break_even": full / (L * hh["minutes"] / 60 * hh["hourly"])}
            x[tag] = res
    return out


def rf_md(c: dict, args) -> str:
    """Section I of docs/ECONOMICS.md: the stand model through the cloud API next to the same weights on own GPUs."""
    Ls = c["loads"]
    cs_ = contours(c, args)
    h = human(c, **_hkw(args))
    lo, hi = h["low"], h["high"]
    head = "| Контур | Показатель | " + " | ".join(load_head(c, i) for i in range(len(Ls))) + " |"
    out = [head, "|---|---|" + "---|" * len(Ls)]
    for x in cs_:
        r = x["real"] or {}
        sh = (f"{r.get('closed', 0)} из {r.get('n', 0)} = {pct(x['share'], 0)} "
              f"({pct_range(r['ci_low'], r['ci_high'])})") if r else "н/д"
        rows = [("Модель, ₽ за диалог", lambda L: fmt(x["per_dialog"][L], 2)),
                ("Модель, ₽ в месяц", lambda L: fmt(x["month"][L], 0))]
        if x.get("gpus"):
            rows.append(("GPU по оценке очереди (1 реплика за раз на карту)",
                         lambda L: f"{x['gpus'][L]['n']} (загрузка в пик {pct(x['gpus'][L]['rho'], 0)})"))
        rows += [("Полная стоимость в месяц (модель + сервер + люди), низкий / высокий",
                  lambda L: f"{rub(x['low'][L]['full'])} / {rub(x['high'][L]['full'])}"),
                 ("Закрыто без менеджера (замер, реальные запросы, 95 % интервал)", lambda L: sh),
                 ("Освобождено часов менеджера в месяц", lambda L: f"{fmt(x['low'][L]['hours'], 0)}-"
                                                                    f"{fmt(x['high'][L]['hours'], 0)}"),
                 ("Окупаемость: нужная доля закрытых, низкий / высокий",
                  lambda L: f"{share_needed(x['low'][L]['break_even'])} / {share_needed(x['high'][L]['break_even'])}"),
                 ("**Чистый эффект в месяц, низкий / высокий**",
                  lambda L: f"**{rub(x['low'][L]['net'])} / {rub(x['high'][L]['net'])}**")]
        for i, (label, f) in enumerate(rows):
            name = f"**{x['label']}**" if i == 0 else ""
            out.append(f"| {name} | {label} | " + " | ".join(f(L) for L in Ls) + " |")
    o = next((x for x in cs_ if x.get("gpus")), None)
    own = next((a for a in c.get("alts") or [] if a["key"] == "own"), None)
    out.append("")
    out.append("Формулы (все суммы в месяц, L = диалогов в месяц, m = 15 или 30 минут, ч = час человека с взносами "
               f"{fmt(lo['hourly'], 0)} или {fmt(hi['hourly'], 0)} ₽):")
    out.append("")
    out.append(f"- полная стоимость = модель + сервер приложения {fmt(c['server_rub_month'], 0)} ₽ + люди "
               f"{fmt(lo['people_hours'], 1)} ч × ч;")
    out.append("- освобождено часов = доля закрытых × L × m / 60; чистый эффект = освобождено часов × ч − полная "
               "стоимость;")
    out.append("- окупаемость = полная стоимость / (L × m / 60 × ч): доля закрытых, при которой эффект равен нулю.")
    if o and own:
        g0 = o["gpus"][Ls[0]]
        out.append(f"- GPU своего контура: время GPU на диалог = {fmt(own['calls'], 2)} вызова модели (замер прогона "
                   f"`{own['commit']}`) × {fmt(GPU_S_PER_CALL, 1)} с на вызов (p50, замер llama.cpp) = "
                   f"{fmt(g0['service_s'], 0)} с; диалогов в пиковый час = L / {fmt(c['days_month'], 0)} / "
                   f"{fmt(WORK_HOURS_DAY, 0)} ч × {fmt(PEAK_FACTOR, 0)} (допущения); карт = вверх(диалогов в час × "
                   f"время / 3600 / {fmt(RHO_TARGET, 1)}). При C: {fmt(o['gpus'][Ls[-1]]['per_hour'], 0)} диалогов в "
                   f"час × {fmt(g0['service_s'], 0)} с = загрузка {fmt(o['gpus'][Ls[-1]]['load'], 2)}, значит "
                   f"{o['gpus'][Ls[-1]]['n']} карты.")
    out.append("")
    out.append(f"Источники цен. Модель стенда {c['model'].split('/')[-1]}: прайс OpenRouter "
               f"{fmt(c['price_in_list'], 2)} $ вход, {fmt(c['price_out_list'], 2)} $ выход за 1 млн токенов "
               f"({c['price_source']}); токены и стоимость каждого вызова: счётчик usage провайдера. Аренда GPU: "
               f"{GPU_RENT_SRC}. Своя карта: оценка, не счёт (docs/MODEL_CHOICE.md). Скорость своего сервера: ответ "
               f"p50 {fmt(o['p50'], 1) if o else 'н/д'} с, p90 {fmt(o['p90'], 1) if o else 'н/д'} с на одной карте, "
               f"когда она ведёт 1 диалог.")
    # conclusions per load
    d = cs_[0]
    A, B, C = Ls[0], Ls[1], Ls[-1]
    rfs = [x for x in cs_ if x["key"] != "default"]
    best_rf = min(rfs, key=lambda x: x["low"][C]["full"]) if rfs else None
    out.append("")
    out.append("Вывод по нагрузкам:")
    out.append("")
    def need(x, L):
        return " / ".join(share_needed(x[tag][L]["break_even"]).replace("не окупается (нужно > 100 %)", "больше 100 %")
                          for tag in ("low", "high"))
    pos_a = [x for x in cs_ if x["high"][A]["net"] > 0]
    rf_a = ", ".join(f"{x['label']}: {rub(x['low'][A]['net'])} / {rub(x['high'][A]['net'])}" for x in rfs)
    out.append(f"- **A ({fmt(A, 0)} в месяц, основной случай): деньгами агент почти не окупается.** В низком сценарии "
               f"чистый эффект отрицательный во всех вариантах. В высоком плюс только у "
               f"{', '.join(x['label'] for x in pos_a) or 'ни одного варианта'}: "
               f"{rub(d['high'][A]['net']) if pos_a else ''} в месяц. Свой сервер: {rf_a} в месяц. Для "
               f"окупаемости модели стенда нужна доля закрытых {need(d, A)}, замер {pct(d['share'], 0)}. Главная "
               f"часть стоимости при A — сервер и часы людей, не модель. Ценность при A: ответ за секунды вместо 2 "
               f"минут, круглосуточно, без выдуманных цен, и {fmt(d['low'][A]['hours'], 0)}-"
               f"{fmt(d['high'][A]['hours'], 0)} часов менеджера в месяц.")
    if rfs:
        out.append(f"- **B ({fmt(B, 0)} в месяц): окупаются все варианты.** Чистый эффект от "
                   f"{rub(min(x['low'][B]['net'] for x in cs_))} до {rub(max(x['high'][B]['net'] for x in cs_))} в "
                   f"месяц. Разницу между вариантами задаёт доля закрытых, а не цена модели; аренда GPU съедает "
                   f"большую часть эффекта в низком сценарии.")
        out.append(f"- **C ({fmt(C, 0)} в месяц): цена модели заметна, но эффект в миллионах рублей.** "
                   f"Облачный API стоит {rub(d['month'][C])} в месяц; "
                   + (f"своему серверу нужно {o['gpus'][C]['n']} карты. " if o else "")
                   + f"Дешевле из вариантов своего сервера при C: {best_rf['label']} "
                     f"({rub(best_rf['low'][C]['full'])} в месяц полной стоимости).")
    return "\n".join(out)


def capacity_md(c: dict) -> str:
    """docs/PILOT.md: how many model calls run at once in the busiest hour, per load and contour (Little's law)."""
    Ls = c["loads"]
    alts = {a["key"]: a for a in c.get("alts") or []}
    rows = [(f"{c['model'].split('/')[-1]}, облачный API (стенд)", c.get("turns_per_dialog") or 0,
             (c.get("time_s") or {}).get("answer_p50") or 0, None,
             "лимит провайдера (OpenRouter); очередь приложения `LLM_MAX_PARALLEL` (по умолчанию 0 = без "
             "ограничения, `app/agent/gate.py`)")]
    if "own" in alts:
        o = alts["own"]
        rows.append(("Qwen3.8-27B, те же веса на своём сервере llama.cpp", o["turns"], o["p50"], o["calls"],
                     "1 вызов за раз на карту: очередь приложения `LLAMACPP_MAX_PARALLEL=1` (`app/agent/gate.py`); "
                     "ожидание идёт в счёт срока реплики `TURN_DEADLINE_S`, клиент видит место в очереди"))
    head = " | ".join(f"{LOAD_NAMES[i]}, {fmt(L, 0)} в месяц" for i, L in enumerate(Ls))
    out = [f"| Контур | Что ограничивает параллельность | Реплик на диалог / ответ p50 | {head} |",
           "|---|---|---|" + "---|" * len(Ls)]
    for label, turns, p50, calls, lim in rows:
        cells = []
        for L in Ls:
            per_hour = L / c["days_month"] / WORK_HOURS_DAY * PEAK_FACTOR
            busy = per_hour * turns * p50 / 3600
            cell = f"{fmt(per_hour, 1)} диалога в пиковый час, одновременно в среднем {fmt(busy, 2) if busy >= 0.01 else 'меньше 0,01'} реплики"
            if calls is not None:
                q = gpus_needed(L, calls, c["days_month"])
                cell += f"; карт: {q['n']} (загрузка {pct(q['rho'], 0)})"
            cells.append(cell)
        out.append(f"| {label} | {lim} | {fmt(turns, 2)} / {fmt(p50, 1)} с | " + " | ".join(cells) + " |")
    out.append("")
    out.append(f"Формула: диалогов в пиковый час = диалогов в месяц / {fmt(c['days_month'], 0)} / "
               f"{fmt(WORK_HOURS_DAY, 0)} ч × {fmt(PEAK_FACTOR, 0)} (допущения: поток идёт 10 часов в день, пиковый "
               f"час вдвое выше среднего); одновременно занятых реплик = диалогов в час × реплик на диалог × ответ p50 "
               f"/ 3600 (закон Литтла, среднее, не пик). Карты своего контура: вверх(диалогов в час × вызовов на "
               f"диалог × {fmt(GPU_S_PER_CALL, 1)} с / 3600 / {fmt(RHO_TARGET, 1)}); при загрузке 0,5 средняя "
               f"очередь перед картой равна одному времени обслуживания. Реплик на диалог и p50 — из сводок прогонов "
               f"eval; это нагрузка eval, у живого чата число реплик на диалог может быть другим.")
    return "\n".join(out)


def form_section4(c: dict, args) -> str:
    """Section 4 of docs/FORM.md (about 1 400-1 700 characters), every number from the run summaries."""
    Ls = c["loads"]
    A, B, C = Ls[0], Ls[1], Ls[-1]
    k = {L: load_costs(c, L) for L in Ls}
    cs_ = {x["key"]: x for x in contours(c, args)}
    d, oh, orent = (cs_.get(x) for x in ("default", "own_hw", "own_rent"))
    h = human(c, **_hkw(args))
    hy = half_year(c)
    r = c.get("real")
    model = c["model"].split("/")[-1]
    p1 = (f"Основной случай: {OWNER_REQUESTS} обращений за полгода ({ORG_SRC}), около {fmt(A, 0)} в месяц. Единица: "
          f"1 диалог клиента. Модель стенда {model} через облачный API: {fmt(c['measured_rub'], 2)} ₽ за диалог eval "
          f"(в среднем {fmt(c['turns_per_dialog'], 1)} реплики, {fmt(c['measured_rub'] / c['turns_per_dialog'], 2)} ₽ "
          f"за реплику) по счётчику usage провайдера, за полгода "
          f"{rub(hy['default'])}; организатор назвал допустимыми «5-7 тыс на полгода». Шаблон считает прайс × "
          f"токены и даёт {fmt(c['sheet_rub'], 2)} ₽ (ячейка I13): провайдер списал на "
          f"{fmt((1 - c['measured_rub'] / c['sheet_rub']) * 100, 0)} % меньше прайса.")
    if oh and orent:
        p1 += (f" Те же веса на своей RTX 3090: {rub(oh['month'][A])} в месяц (амортизация) или "
               f"{rub(orent['month'][A])} (аренда GPU в РФ).")
    rr = [a for a in refs(c) if a["cost"] == "tokens"]
    if rr:
        p1 += (" Для сравнения, не используются (закрытые веса): " + ", ".join(
            f"{a['label']} {fmt(a['rub'][A], 2)} ₽" for a in rr) + " за диалог.")
    shares = ", ".join(f"{lab} {pct(x['share'], 0)}" for lab, x in (("своя Qwen", oh),) if x)
    first = replay_closed_first()
    p2 = ("Закрыто без менеджера (определения: таблица «Что значит „закрыто“», README): "
          + (f"{pct(r['closed_share'], 0)} на {r['n']} реальных запросах eval ({r['closed']} из {r['n']}, "
             f"интервал {pct_range(r['ci_low'], r['ci_high'])})" if r else pct(c['closed_share'], 0))
          + (f", {pct(first, 0)} первым ответом на 495 обращениях" if first is not None else ""))
    p2 += (f"{'; ' + shares + ' (eval)' if shares else ''}. Полная стоимость при A с сервером и людьми "
           f"{rub_range(d['low'][A]['full'], d['high'][A]['full'])} в месяц. База заказчика 500 × 30 минут = 250 "
           f"часов за полгода, агент освобождает {fmt(125 * c['closed_share'], 0)}-{fmt(250 * c['closed_share'], 0)} "
           f"из них. Это время и скорость, не деньги бюджета: менеджеры ведут и почту. При A условный эффект "
           f"около нуля ({rub(d['low'][A]['net'])} / {rub(d['high'][A]['net'])} в месяц), ценность — "
           f"ответ за секунды вместо 2 минут (скорость: раздел 2) и круглосуточно. При B "
           f"({fmt(B, 0)} в месяц, карточка) окупаются все варианты, при C ({fmt(C, 0)}, слайд) эффект модели "
           f"стенда {rub(d['low'][C]['net'])} .. {rub(d['high'][C]['net'])} в месяц.")
    p3 = (f"Токены в день (вход + выход) A / B / C: "
          f"{' / '.join(tok(k[L]['tin_day'] + k[L]['tout_day']) for L in Ls)}; модель "
          f"{' / '.join(fmt(k[L]['model_day'], 2 if k[L]['model_day'] < 10 else 0) for L in Ls)} ₽ в день. Час человека "
          f"{fmt(h['low']['hourly'], 0)}-{fmt(h['high']['hourly'], 0)} ₽: наше допущение, заказчик подставит свою "
          f"(tools/cost_sheet.py --rate). Формулы, источники цен и сравнение с порогом окупаемости: docs/ECONOMICS.md.")
    return f"{p1}\n\n{p2}\n\n{p3}"


def fetch_stats(url: str, token: str) -> dict:
    req = urllib.request.Request(url, headers={"X-Manager-Token": token})
    with urllib.request.urlopen(req, timeout=15) as r:  # noqa: S310
        return json.loads(r.read())


def parse_extra(items: list[str]) -> list[dict]:
    out = []
    for it in items or []:
        name, spec = it.split("=", 1)
        pin, pout, cur = spec.split(":")
        out.append({"name": name, "model": name, "price_in": float(pin), "price_out": float(pout),
                    "currency": "USD" if cur.upper() in ("USD", "$") else "RUB"})
    return out


def build(args) -> dict:
    run = runs.load_run(args.run, allow_small=args.allow_small)
    models = load_models(Path(args.models))
    sp = summary_path(run)
    summ = load_summary(sp) if (sp and sp.exists() and not args.run_jsonl) else None
    per = split = None
    if summ:
        kp_share, real, split = summ.get("kp_share"), real_from_summary(summ), split_from_summary(run, summ)
        src = str(sp.relative_to(ROOT))
    else:
        jsonl = Path(args.run_jsonl) if args.run_jsonl else runs.run_jsonl(run)
        has_jsonl = bool(jsonl and jsonl.exists())
        per, kp_share = dialog_usage(jsonl) if has_jsonl else (None, None)
        real = runs.real_outcomes(runs.load_cases(jsonl)) if has_jsonl else None
        src = str(jsonl) if has_jsonl else None
        print(f"note: no summary {sp and sp.relative_to(ROOT)}; read {src or 'no JSONL'}. Build the summary with "
              f"tools/summarize_run.py so a fresh clone gives the same numbers.", file=sys.stderr)
    eval_rate = args.eval_usd_rub or run.get("usd_rub") or ((summ or {}).get("cost_per_dialog") or {}).get("usd_rub")
    loads = (args.load_a, args.load_b, args.load_c)
    c = compute(run, models, args.usd_rub, eval_usd_rub=eval_rate, per=per, kp_share=kp_share,
                db=Path(args.dialogs_db) if args.dialogs_db else None, extra=parse_extra(args.extra_price),
                server_rub=args.server_rub_month, skip=tuple(args.skip_preset or ()), real=real,
                loads=loads, days_month=args.days_month, split=split,
                tokens_cached=((summ or {}).get("totals") or {}).get("tokens_cached"))
    c["detail_source"] = src
    c["alts"] = [] if args.no_alts else alt_runs(loads)
    c["report"] = runs.find_report(run)
    c["run_path"] = str(Path(args.run).resolve().relative_to(ROOT)) if Path(args.run).resolve().is_relative_to(ROOT) \
        else args.run
    if args.stats_url:
        st = fetch_stats(args.stats_url, args.manager_token or "")
        c["stand"] = {"dialogs": st.get("dialogs", 0), "avg_cost_rub_per_dialog": st.get("avg_cost_rub_per_dialog"),
                      "closed_without_manager": st.get("closed_without_manager"),
                      "handoff_share": st.get("handoff_share")}
    return c


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--usd-rub", type=float, required=True,
                   help="RUB per 1 USD: the official rate of ЦБ РФ for the date (cell I3 asks for 26.11.2026). "
                        "Source: https://www.cbr.ru/scripts/XML_daily.asp?date_req=26/11/2026")
    p.add_argument("--run", default=str(source_run()),
                   help="eval run: a summary of eval/summaries/ (default: SOURCE_RUN of tools/Makefile.inc) or a "
                        "last_run.json-style file")
    p.add_argument("--allow-small", action="store_true",
                   help=f"build from a run with fewer than {runs.MIN_DIALOGS} dialogs (a partial rerun); off by default")
    p.add_argument("--run-jsonl", help="per-case JSONL of the run (default: the `jsonl` field of the summary)")
    p.add_argument("--dialogs-db", default=str(ROOT / "var" / "dialogs.sqlite"),
                   help="dialogs database with the `steps` table, for the split by step")
    p.add_argument("--models", default=str(ROOT / "app" / "agent" / "models.yaml"))
    p.add_argument("--eval-usd-rub", type=float,
                   help="rate that the eval used for cost_rub (default: `usd_rub` in the run, else "
                        "usd_rub_default of models.yaml)")
    p.add_argument("--template", default=str(DEFAULT_TEMPLATE), help="organizer's xlsx template")
    p.add_argument("--out", default=str(DEFAULT_OUT), help="filled xlsx")
    p.add_argument("--recalc", choices=("auto", "soffice", "xml", "none"), default="auto",
                   help="cache the formula values: LibreOffice headless (auto picks it when installed) or a direct "
                        "write of the computed values into the sheet XML")
    p.add_argument("--server-rub-month", type=float, default=SERVER_RUB_MONTH,
                   help="monthly price of one 2 vCPU / 4 GB server, RUB (docs/ECONOMICS.md)")
    p.add_argument("--load-a", type=int, default=LOAD_A,
                   help="load A, dialogs per month: ~500 chat requests per half-year (owner at the kick-off)")
    p.add_argument("--load-b", type=int, default=LOAD_B,
                   help="load B, dialogs per month: 1000-2000 a month in all channels (task card)")
    p.add_argument("--load-c", type=int, default=LOAD_C,
                   help="load C, dialogs per month: ~500 a day (task slide) x 30")
    p.add_argument("--days-month", type=float, default=DAYS_MONTH, help="days per month for the per-day numbers")
    p.add_argument("--rate", type=float,
                   help="the customer's own hourly cost of one support person with contributions, RUB; replaces "
                        "both the low and the high rate (our assumption: salary × (1 + tax) / hours)")
    p.add_argument("--salary-low", type=float, default=SALARY_LOW)
    p.add_argument("--salary-high", type=float, default=SALARY_HIGH)
    p.add_argument("--employer-tax", type=float, default=EMPLOYER_TAX)
    p.add_argument("--hours-month", type=float, default=HOURS_MONTH)
    p.add_argument("--kb-hours-week", type=float, default=KB_HOURS_WEEK,
                   help="hours a week of the knowledge-base owner on the shop side (assumption)")
    p.add_argument("--ops-hours-month", type=float, default=OPS_HOURS_MONTH,
                   help="hours a month for monitoring, feed checks and model updates (assumption)")
    p.add_argument("--no-alts", action="store_true", help="do not read the GigaChat and own-contour summaries")
    p.add_argument("--extra-price", action="append", metavar="NAME=IN:OUT:CUR",
                   help="a price-list model not in models.yaml, prices per 1M tokens, CUR = RUB or USD")
    p.add_argument("--skip-preset", action="append", metavar="NAME",
                   help="leave a models.yaml preset out of the price table (for example a stale price)")
    p.add_argument("--stats-url", help="GET /api/manager/stats of a running stand, for a cross-check")
    p.add_argument("--manager-token", help="X-Manager-Token for --stats-url")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--markdown", action="store_true", help="print the price-list table")
    g.add_argument("--economics", action="store_true", help="print the tables of docs/ECONOMICS.md")
    g.add_argument("--models-md", action="store_true", help="print the three measured model rows")
    g.add_argument("--json", action="store_true", help="print the summary as JSON")
    g.add_argument("--loads", action="store_true", help="print the three-load table")
    g.add_argument("--form", action="store_true", help="print section 4 of docs/FORM.md")
    p.add_argument("--no-xlsx", action="store_true", help="do not write the xlsx")
    return p


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    c = build(args)
    if not args.no_xlsx:
        tpl = Path(args.template)
        if not tpl.exists():
            print(f"template not found: {tpl} (use --template or --no-xlsx)", file=sys.stderr)
            return 2
        out = Path(args.out)
        fill_template(tpl, out, c)
        c["xlsx_rub"] = sheet_total_from_xlsx(out)
        c["recalc"] = recalc(out, c["usd_rub"], args.recalc)
        c["xlsx_cached_total"] = cached_total(out) if c["recalc"] != "none" else None
    if args.json:
        print(json.dumps(c, ensure_ascii=False, indent=1, default=str))
    elif args.markdown:
        print(cost_table_md(c))
    elif args.economics:
        print(economics_md(c, args))
    elif args.models_md:
        print(models_md(c))
    elif args.loads:
        print(loads_md(c, args))
    elif args.form:
        print(form_section4(c, args))
    else:
        print(f"unit: {c['unit']}; run {c['date']}, {c['n_dialogs']} dialogs, commit {c['commit']}, {c['model']}")
        print(c["split_note"])
        for s in c["sheet"]:
            print(f"  {s['step']}: calls {s['calls']:.3f}, in {s['tokens_in']:.0f}, out {s['tokens_out']:.0f}, "
                  f"{row_rub(s, c['usd_rub']):.4f} RUB"
                  + (f" (measured {s['measured_rub']:.4f})" if "measured_rub" in s else ""))
        print(f"price in: list {c['price_in_list']} -> effective {c['price_in_effective']:.5f} per 1M "
              f"(implied cache share {c['implied_cache_share'] * 100:.1f} %, estimate)")
        print("\n".join(comment_lines(c)))
        if not args.no_xlsx:
            print(f"written: {args.out}; formula values cached by: {c['recalc']}")
    if not args.no_xlsx and args.recalc != "none":
        cached = c.get("xlsx_cached_total")
        if cached is None:
            print("FAIL: the total cell I13 has no cached number after the recalculation", file=sys.stderr)
            return 1
        dev = (cached / c["measured_rub"] - 1) * 100 if c["measured_rub"] else 0.0
        ok = abs(dev) <= CHECK_LIMIT * 100
        print(f"check: cached I13 = {cached:.4f} RUB/dialog vs measured {c['measured_rub']:.4f} -> {dev:+.2f} % "
              f"({'OK' if ok else 'FAIL'}, limit {CHECK_LIMIT * 100:.0f} %)", file=sys.stderr if args.json else sys.stdout)
        return 0 if ok else 1
    xr = c.get("xlsx_rub", c["sheet_rub"])
    return 0 if abs(xr - c["measured_rub"]) <= CHECK_LIMIT * max(c["measured_rub"], 1e-9) else 1


if __name__ == "__main__":
    sys.exit(main())
