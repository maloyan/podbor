"""Fill the organizer's cost sheet and print the economics tables from the measured eval run.

USAGE
    uv run python tools/cost_sheet.py --usd-rub 79.5
    uv run python tools/cost_sheet.py --usd-rub 79.5 --markdown          # README cost table only
    uv run python tools/cost_sheet.py --usd-rub 79.5 --economics         # all tables of docs/ECONOMICS.md
    uv run python tools/cost_sheet.py --usd-rub 79.5 --json              # machine-readable summary
    uv run python tools/cost_sheet.py --usd-rub 79.5 --loads             # three loads: tokens and ₽ per day, month, year
    uv run python tools/cost_sheet.py --usd-rub 79.5 --form              # section 4 of docs/FORM.md
    uv run python tools/cost_sheet.py --usd-rub 79.5 --load-a 83 --load-b 1500 --load-c 15000 --days-month 30
    uv run python tools/cost_sheet.py --usd-rub 79.5 --stats-url http://127.0.0.1:8791/api/manager/stats \
        --manager-token "$MANAGER_TOKEN"                                   # cross-check with a running stand

Unit: one «запрос» = ONE CLIENT DIALOG, from the first message to the selection or the hand-off.

Sources (nothing is hard-coded):
- eval/last_run.json: dialogs, totals of calls, tokens and cost (OpenRouter `usage.cost`, so cache discounts
  are inside), share closed with no manager, commit, date, model.
- the run JSONL named in last_run.json (`jsonl`): per-turn `done.usage` per dialog, and the КП share.
- var/dialogs.sqlite, table `steps`: the model call that produced each tool batch and each answer that the
  checker rejected carries its tokens and cost. The remainder of a dialog's calls is the final answer step.
  If the database is missing or does not cover the run, the sheet gets one row with the totals (no split).
- app/agent/models.yaml: list prices per 1M tokens of every preset.

The template formula is C*(D*F+E*G)/1e6*rate, with no cache term. The tool writes the EFFECTIVE input price
(billed cost minus output at list price, divided by input tokens), checks that the sheet reproduces the
measured cost per dialog within 5 %, and prints the check. The rolling summary of old turns is built by
code (app/agent/memory.py), not by a model call, so the sheet has no summary row.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import urllib.request
from collections import defaultdict
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TEMPLATE = ROOT.parent / "data" / "cost_template" / "ИИкузница — калькулятор экономики решения.xlsx"
DEFAULT_OUT = ROOT / "docs" / "cost" / "ИИкузница_калькулятор_Подбор.xlsx"
# Three loads, dialogs per month. Each source gives another number, so the documents show all three side by side.
#   A: ответы заказчика на кик-оффе 26.11.2026: ~500 запросов в чат за полгода (and 495 records in the given data)
#   B: task card: 1000-2000 requests a month in all channels, middle = 1 500
#   C: task slide: ~500 requests a day (growth target) × 30 days
LOAD_A, LOAD_B, LOAD_C = 83, 1500, 15000
LOADS = (LOAD_A, LOAD_B, LOAD_C)
LOAD_NAMES = ("A", "B", "C")
LOAD_SOURCES = ("кик-офф: ~500 в чат за полгода", "карточка: 1000-2000 в месяц", "слайд: ~500 в день")
DAYS_MONTH = 30.0               # calendar days per month for the per-day numbers
OWNER_REQUESTS, OWNER_MIN = 500, 30.0  # the owner's baseline at the kick-off: «сокращаем 500 умножить на 30»
CACHE_READ_FACTOR = 0.1  # Anthropic prompt-cache read price = 0.1 × input price; used only for the implied share

# Assumptions for docs/ECONOMICS.md. Each one has a source in that file; change them with the CLI flags.
SERVER_RUB_MONTH = 5480.0      # Timeweb Cloud MSK Ultra 50: 2 vCPU, 4 GB, 50 GB NVMe (timeweb.cloud, 2026-11-26)
GPU_RUB_MONTH = 187200.0       # Cloud.ru 1 x A100 80 GB, 260 RUB/h without VAT x 720 h (estimate, 2026-11-26)
SALARY_LOW, SALARY_HIGH = 70000.0, 120000.0   # RUB per month gross, operator / inside sales in Moscow
EMPLOYER_TAX = 0.302           # insurance contributions 30 % + accident insurance 0.2 %
HOURS_MONTH = 165.0            # 40-hour week, about 1,970 hours a year / 12
MIN_LOW, MIN_HIGH = 15.0, 30.0  # minutes per dialog (task card)
KP_MIN_LOW, KP_MIN_HIGH = 10.0, 20.0  # minutes per КП by hand (task card); shown, not in the saving


# ---------- data ----------

def load_models(path: Path) -> dict:
    return yaml.safe_load(path.read_text())


def preset_for(models: dict, model_id: str) -> tuple[str, dict]:
    for name, p in models["presets"].items():
        if p["model"] == model_id:
            return name, p
    raise SystemExit(f"model {model_id!r} from the run is not in models.yaml")


def dialog_usage(jsonl: Path) -> tuple[dict[str, dict], float | None]:
    """Sum `done.usage` per dialog id; also return the share of dialogs that produced a КП."""
    per: dict[str, dict] = {}
    kp = n = 0
    for line in jsonl.read_text().splitlines():
        if not line.strip():
            continue
        rec = json.loads(line)
        n += 1
        obs = (rec.get("result") or {}).get("observed") or {}
        kp += bool(obs.get("kp"))
        for t in rec.get("transcript") or []:
            d = t.get("done") or {}
            if not d.get("dialog_id"):
                continue
            u = per.setdefault(d["dialog_id"], {"calls": 0, "tokens_in": 0, "tokens_out": 0, "cost_rub": 0.0})
            for k in u:
                u[k] += (d.get("usage") or {}).get(k, 0) or 0
    return per, (kp / n if n else None)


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
        return total_row, "split: run JSONL totals differ from last_run.json, one row with the totals"
    out = [
        {"step": "Выбор инструментов (поиск, варианты, цена, КП, передача)", **agg["tool"]},
        {"step": "Финальный ответ (JSON для проверки кодом)", **agg["final"]},
        {"step": "Ответ, отклонённый проверкой (повтор)", **agg["check"]},
    ]
    out = [r for r in out if r["calls"] > 0]
    return out, (f"split: steps table of {db.name}, {covered} of {len(per)} dialogs have tool steps; "
                 f"dialogs with no tool step count fully as final answers")


# ---------- money ----------

def compute(run: dict, models: dict, usd_rub: float, *, eval_usd_rub: float | None = None,
            per: dict | None = None, kp_share: float | None = None, db: Path | None = None,
            extra: list[dict] | None = None, server_rub: float = SERVER_RUB_MONTH,
            skip: tuple[str, ...] = (),
            loads: tuple[int, ...] = LOADS, days_month: float = DAYS_MONTH) -> dict:
    n = run["n_dialogs"]
    name, preset = preset_for(models, run["model"])
    eval_rate = eval_usd_rub or run.get("usd_rub") or models.get("usd_rub_default", 80.0)
    cur = preset["currency"]
    to_cur = (1 / eval_rate) if cur == "USD" else 1.0          # eval RUB -> preset currency
    to_rub = usd_rub if cur == "USD" else 1.0                   # preset currency -> RUB at the given rate
    tot = run["totals"]
    pin, pout = float(preset["price_in"]), float(preset["price_out"])
    billed = tot["cost_rub"] * to_cur
    eff_in = (billed - tot["tokens_out"] * pout / 1e6) / tot["tokens_in"] * 1e6
    implied_cache = max(0.0, min(1.0, (1 - eff_in / pin) / (1 - CACHE_READ_FACTOR))) if pin else 0.0

    rows, note = split_rows(run, per, db)
    sheet = []
    for r in rows:
        calls = r["calls"] / n
        sheet.append({"step": r["step"], "model": run["model"], "calls": calls,
                      "tokens_in": r["tokens_in"] / r["calls"], "tokens_out": r["tokens_out"] / r["calls"],
                      "price_in": eff_in, "price_out": pout, "currency": cur,
                      "measured_rub": r["cost_rub"] * to_cur * to_rub / n})
    sheet_rub = sum(row_rub(s, usd_rub) for s in sheet)
    measured_rub = run["per_dialog"]["cost_rub_mean"] * to_cur * to_rub
    list_rub = (tot["tokens_in"] * pin + tot["tokens_out"] * pout) / 1e6 / n * to_rub

    tin_d, tout_d = tot["tokens_in"] / n, tot["tokens_out"] / n
    table = [{"name": f"{name} (по умолчанию)", "model": run["model"], "price_in": pin, "price_out": pout,
              "currency": cur, "rub": measured_rub, "status": "замер (с кэшем промпта)"},
             {"name": f"{name} без кэша", "model": run["model"], "price_in": pin, "price_out": pout,
              "currency": cur, "rub": list_rub, "status": "расчёт, не замер"}]
    for pname, p in models["presets"].items():
        if pname == name or pname in skip or not (p["price_in"] or p["price_out"]):
            continue
        table.append(_alt(pname, p, tin_d, tout_d, usd_rub,
                          "расчёт, не замер; прогнана на 5 репликах тестового каталога" if p.get("tested")
                          else "расчёт, не замер; не тестировалась"))
    for e in extra or []:
        table.append(_alt(e["name"], e, tin_d, tout_d, usd_rub, "расчёт по прайсу, не тестировалась"))
    for t in table:
        t["month"] = {L: t["rub"] * L for L in loads}

    return {
        "unit": "1 диалог клиента",
        "date": run["date"], "commit": run.get("commit"), "model": run["model"], "preset": name,
        "n_dialogs": n, "usd_rub": usd_rub, "eval_usd_rub": eval_rate,
        "closed_share": run.get("closed_without_manager_share"), "kp_share": kp_share,
        "pass_rate": run.get("pass_rate"),
        "tokens_in_per_dialog": tin_d, "tokens_out_per_dialog": tout_d,
        "calls_per_dialog": tot["llm_calls"] / n, "turns_per_dialog": run["per_dialog"].get("turns_mean"),
        "cost_p90_rub": run["per_dialog"].get("cost_rub_p90", 0) * to_cur * to_rub,
        "price_in_list": pin, "price_out_list": pout, "price_in_effective": eff_in,
        "implied_cache_share": implied_cache,
        "sheet": sheet, "split_note": note,
        "sheet_rub": sheet_rub, "measured_rub": measured_rub, "list_rub": list_rub,
        "check_ok": abs(sheet_rub - measured_rub) <= 0.05 * measured_rub if measured_rub else sheet_rub == 0,
        "server_rub_month": server_rub, "loads": list(loads), "days_month": days_month,
        "time_s": run.get("time_s") or {},
        "server_rub_per_dialog": {L: server_rub / L for L in loads},
        "models": table,
    }


def _alt(name: str, p: dict, tin: float, tout: float, usd_rub: float, status: str) -> dict:
    rate = usd_rub if p["currency"] == "USD" else 1.0
    rub = (tin * float(p["price_in"]) + tout * float(p["price_out"])) / 1e6 * rate
    return {"name": name, "model": p.get("model", name), "price_in": float(p["price_in"]),
            "price_out": float(p["price_out"]), "currency": p["currency"], "rub": rub, "status": status}


def row_rub(s: dict, usd_rub: float) -> float:
    """The template formula of column I: C*(D*F+E*G)/1e6*IF(H="$",rate,1)."""
    return s["calls"] * (s["tokens_in"] * s["price_in"] + s["tokens_out"] * s["price_out"]) / 1e6 * (
        usd_rub if s["currency"] == "USD" else 1.0)


# ---------- xlsx ----------

def comment_lines(c: dict) -> list[str]:
    srv = c["server_rub_per_dialog"]
    per = ", ".join(f"{fmt(srv[L], 2)} ₽/диалог при {fmt(L, 0)}" for L in c["loads"])
    return [
        (f"Запрос = 1 диалог клиента (от 1-го сообщения до подбора или передачи менеджеру). Замер: eval "
         f"{c['date'][:10]}, {c['n_dialogs']} диалогов, commit {c['commit']}, {c['model']}, стоимость из "
         f"usage.cost OpenRouter. Сводку старых реплик делает код, отдельного вызова модели нет."),
        (f"Цена входа эффективная: {fmt(c['price_in_effective'], 4)} $ за 1 млн (прайс {fmt(c['price_in_list'], 2)} $, "
         f"кэш промпта ≈{c['implied_cache_share']*100:.0f} %, оценка). Сервер 2 vCPU/4 ГБ "
         f"{fmt(c['server_rub_month'], 0)} ₽/мес: {per} диал./мес (нагрузки A, B, C: кик-офф, карточка, слайд)."),
        (f"Цифру двигают: модель и её прайс, доля кэша (без кэша {fmt(c['list_rub'], 2)} ₽/диалог), длина "
         f"диалога, доля передач менеджеру. Токены и ₽ в день, год, экономия: docs/ECONOMICS.md, tools/cost_sheet.py."),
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
        ws[f"F{i}"] = round(s["price_in"], 6)
        ws[f"G{i}"] = s["price_out"]
        ws[f"H{i}"] = "$" if s["currency"] == "USD" else "₽"
    for i, line in enumerate(comment_lines(c), start=17):
        ws[f"A{i}"] = line
    out.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out)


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
             "price_in": ws[f"F{i}"].value, "price_out": ws[f"G{i}"].value,
             "currency": "USD" if ws[f"H{i}"].value == "$" else "RUB"}
        total += row_rub(s, rate)
    return total


# ---------- markdown ----------

def fmt(x: float, nd: int = 2) -> str:
    s = f"{x:,.{nd}f}".replace(",", " ").replace(".", ",")
    return s


def pct(x: float | None) -> str:
    return fmt((x or 0.0) * 100, 1) + "\u00a0%"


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
    return f"{_short(x, div)} {u} ₽".replace("  ", " ")


def rub_range(lo: float, hi: float) -> str:
    """A range in the unit of the upper end: 6,6-23 тыс. ₽, 1,2-4,1 млн ₽."""
    div, u = _unit(hi)
    return f"{_short(lo, div)}-{_short(hi, div)} {u} ₽".replace("  ", " ")


def load_head(c: dict, i: int) -> str:
    name = LOAD_NAMES[i] if i < len(LOAD_NAMES) else str(i + 1)
    src = LOAD_SOURCES[i] if i < len(LOAD_SOURCES) else ""
    return f"{name}, {fmt(c['loads'][i], 0)} в месяц ({src})" if src else f"{name}, {fmt(c['loads'][i], 0)} в месяц"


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
    Ls = c["loads"]
    head = " | ".join(f"₽ в месяц, {LOAD_NAMES[i]} ({fmt(L, 0)})" for i, L in enumerate(Ls))
    lines = [f"| Модель | Цена вход / выход за 1 млн | ₽ за диалог | {head} | Статус |",
             "|---|---|---|" + "---|" * len(Ls) + "---|"]
    for t in c["models"]:
        cur = "$" if t["currency"] == "USD" else "₽"
        months = " | ".join(fmt(t["month"][L], 0) for L in Ls)
        lines.append(f"| {t['name']} | {fmt(t['price_in'], 2)} / {fmt(t['price_out'], 2)} {cur} | "
                     f"{fmt(t['rub'], 2)} | {months} | {t['status']} |")
    srv = c["server_rub_per_dialog"]
    lines.append(f"| Сервер 2 vCPU / 4 ГБ | {fmt(c['server_rub_month'], 0)} ₽ в месяц | "
                 f"{' / '.join(fmt(srv[L], 2) for L in Ls)} | "
                 + " | ".join(fmt(c['server_rub_month'], 0) for _ in Ls) + " | прайс |")
    lines.append("")
    lines.append(f"Замер: eval {c['date'][:10]}, {c['n_dialogs']} диалогов, commit `{c['commit']}`, курс "
                 f"{fmt(c['usd_rub'], 4)} ₽/$. Токены на диалог: {fmt(c['tokens_in_per_dialog'], 0)} вход, "
                 f"{fmt(c['tokens_out_per_dialog'], 0)} выход. Нагрузки: A = ответы заказчика на кик-оффе 26.11.2026, "
                 f"B = карточка задачи, C = слайд задачи. Расчёт для других моделей: те же токены, прайс без "
                 f"кэша. Команда: `uv run python tools/cost_sheet.py --usd-rub <курс ЦБ> --markdown`.")
    return "\n".join(lines)


def human(c: dict, *, salary=(SALARY_LOW, SALARY_HIGH), tax=EMPLOYER_TAX, hours=HOURS_MONTH,
          minutes=(MIN_LOW, MIN_HIGH), closed_delta=0.0, model_mult=1.0, model_rub=None) -> dict:
    """Low and high scenario of the human time and the saving per month, for each load.

    Saving = share closed with no manager × minutes per dialog × hourly cost. Dialogs handed to a manager and
    the КП minutes are not counted (the owner's own formula is «500 × 30 минут»)."""
    closed = max(0.0, min(1.0, (c["closed_share"] or 0.0) + closed_delta))
    model_rub = (c["measured_rub"] if model_rub is None else model_rub) * model_mult
    srv = c["server_rub_month"]
    out = {}
    for tag, sal, mins in (("low", salary[0], minutes[0]), ("high", salary[1], minutes[1])):
        hourly = sal * (1 + tax) / hours
        per_dialog_human = mins / 60 * hourly
        saving_per_dialog = closed * per_dialog_human
        res = {"hourly": hourly, "minutes": mins, "human_per_dialog": per_dialog_human,
               "saving_per_dialog": saving_per_dialog}
        for L in c["loads"]:
            cost = model_rub * L + srv
            res[L] = {"human": per_dialog_human * L, "human_hours": mins / 60 * L, "saving": saving_per_dialog * L,
                      "cost": cost, "hours": closed * mins / 60 * L, "net": saving_per_dialog * L - cost,
                      "break_even_closed": (model_rub + srv / L) / per_dialog_human}
        margin = saving_per_dialog - model_rub
        res["break_even_dialogs"] = srv / margin if margin > 0 else float("inf")
        out[tag] = res
    return out


def _hkw(args) -> dict:
    return dict(salary=(args.salary_low, args.salary_high), tax=args.employer_tax, hours=args.hours_month)


def owner_md(c: dict) -> str:
    """The owner's baseline in her own arithmetic, then the card range, then our measured share."""
    closed = c["closed_share"] or 0.0
    hy_hi = OWNER_REQUESTS * OWNER_MIN / 60
    hy_lo = OWNER_REQUESTS * MIN_LOW / 60
    return (f"Базовая линия заказчика (ответы заказчика на кик-оффе 26.11.2026): «ответ на каждый вопрос занимает "
            f"порядка 30 минут у менеджера… сокращаем 500 умножить на 30». {OWNER_REQUESTS} запросов × "
            f"{OWNER_MIN:.0f} минут = {fmt(hy_hi, 0)} часов работы менеджеров за полгода на чат, около "
            f"{fmt(hy_hi / 6, 0)} часов в месяц. Карточка задачи даёт 15-30 минут на диалог: {fmt(hy_lo, 0)}-"
            f"{fmt(hy_hi, 0)} часов за полгода. Агент в eval закрыл без менеджера {pct(closed)} диалогов "
            f"(`eval/last_run.json`). Значит, на этом объёме он освобождает {fmt(hy_lo * closed, 0)}-"
            f"{fmt(hy_hi * closed, 0)} часов за полгода, {fmt(hy_lo * closed / 6, 0)}-{fmt(hy_hi * closed / 6, 0)} "
            f"часов в месяц (низкий: 15 минут, высокий: 30 минут).")


def loads_md(c: dict, args) -> str:
    """Three loads side by side: tokens and money per day, month, year; hours and money saved."""
    h = human(c, **_hkw(args))
    Ls = c["loads"]
    k = {L: load_costs(c, L) for L in Ls}
    lo, hi = h["low"], h["high"]
    rows = [
        ("Диалогов в месяц / в день", lambda L: f"{fmt(L, 0)} / {fmt(k[L]['dialogs_day'], 1)}"),
        ("Токены модели в день, вход / выход", lambda L: f"{tok(k[L]['tin_day'])} / {tok(k[L]['tout_day'])}"),
        ("Модель, ₽ в день", lambda L: fmt(k[L]["model_day"], 2)),
        ("Модель + сервер, ₽ в день", lambda L: fmt(k[L]["total_day"], 0)),
        ("Модель + сервер, ₽ в месяц", lambda L: f"**{fmt(k[L]['total_month'], 0)}**"),
        ("Модель + сервер, ₽ в год", lambda L: fmt(k[L]["total_year"], 0)),
        ("Часы менеджеров на эти диалоги без агента, в месяц (15-30 мин)",
         lambda L: f"{fmt(lo[L]['human_hours'], 0)}-{fmt(hi[L]['human_hours'], 0)}"),
        (f"Часы, которые освобождает агент, в месяц ({pct(c['closed_share'])} × 15 / 30 мин)",
         lambda L: f"{fmt(lo[L]['hours'], 0)} / {fmt(hi[L]['hours'], 0)}"),
        ("Экономия времени в месяц, низкий-высокий", lambda L: rub_range(lo[L]["saving"], hi[L]["saving"])),
        ("Чистый эффект в месяц (экономия − модель − сервер), низкий-высокий",
         lambda L: rub_range(lo[L]["net"], hi[L]["net"])),
    ]
    out = ["| | " + " | ".join(load_head(c, i) for i in range(len(Ls))) + " |",
           "|---|" + "---|" * len(Ls)]
    for label, f in rows:
        out.append(f"| {label} | " + " | ".join(f(L) for L in Ls) + " |")
    t = c.get("time_s") or {}
    out.append("")
    out.append(f"Токены в день = токены на диалог из eval ({fmt(c['tokens_in_per_dialog'], 0)} вход, "
               f"{fmt(c['tokens_out_per_dialog'], 0)} выход) × диалогов в день, месяц = {c['days_month']:.0f} дней. "
               f"Модель = счёт OpenRouter, {fmt(c['measured_rub'], 2)} ₽ за диалог. Сервер {fmt(c['server_rub_month'], 0)} ₽ "
               f"в месяц, один при всех трёх нагрузках. Час менеджера с взносами {fmt(lo['hourly'], 0)}-"
               f"{fmt(hi['hourly'], 0)} ₽: наше допущение (docs/ECONOMICS.md).")
    if t.get("first_work_event_p50") is not None and t.get("answer_p50") is not None:
        out.append("")
        out.append(f"Скорость (eval): первый шаг агента виден клиенту через {fmt(t['first_work_event_p50'], 1)} с (p50), "
                   f"полный ответ через {fmt(t['answer_p50'], 1)} с (p50), {fmt(t.get('answer_p90', 0), 1)} с (p90). "
                   f"Сейчас менеджер отвечает в чате примерно через 2 минуты (ответы заказчика на кик-оффе 26.11.2026).")
    return "\n".join(out)


def economics_md(c: dict, args) -> str:
    Ls = c["loads"]
    kw = _hkw(args)
    h = human(c, **kw)
    s = []
    s.append("### A. Измерено (eval)\n")
    s.append("| Показатель | Значение |\n|---|---|")
    t = c.get("time_s") or {}
    for key, v in [("Единица", "1 диалог клиента, от первого сообщения до подбора или передачи менеджеру"),
                   ("Прогон", f"{c['date'][:10]}, commit `{c['commit']}`, {c['n_dialogs']} диалогов"),
                   ("Модель", c["model"]),
                   ("Реплик клиента на диалог", fmt(c["turns_per_dialog"] or 0, 2)),
                   ("Вызовов модели на диалог", fmt(c["calls_per_dialog"], 2)),
                   ("Токены на диалог, вход / выход",
                    f"{fmt(c['tokens_in_per_dialog'], 0)} / {fmt(c['tokens_out_per_dialog'], 0)}"),
                   ("Стоимость модели на диалог, среднее / p90",
                    f"{fmt(c['measured_rub'], 2)} ₽ / {fmt(c['cost_p90_rub'], 2)} ₽"),
                   ("Та же стоимость без кэша промпта (расчёт)", f"{fmt(c['list_rub'], 2)} ₽"),
                   ("Доля диалогов без менеджера", pct(c['closed_share'])),
                   ("Доля диалогов с черновиком КП (в экономию не входит)", pct(c['kp_share'])),
                   ("Первый шаг агента виден клиенту, p50",
                    f"{fmt(t['first_work_event_p50'], 1)} с" if "first_work_event_p50" in t else "н/д"),
                   ("Полный ответ на реплику, p50 / p90",
                    f"{fmt(t['answer_p50'], 1)} с / {fmt(t.get('answer_p90', 0), 1)} с" if "answer_p50" in t else "н/д"),
                   ("Курс", f"{fmt(c['usd_rub'], 4)} ₽ за 1 $")]:
        s.append(f"| {key} | {v} |")
    s.append("\n### B. Три нагрузки: токены и деньги в день, месяц, год\n")
    s.append(loads_md(c, args))
    s.append("\n### C. Человек: базовая линия заказчика и экономия\n")
    s.append(owner_md(c))
    s.append("")
    s.append("| Сценарий | Час менеджера с взносами | Минут на диалог | Человек, ₽ за диалог | Экономия на диалог | "
             "Часов освобождается в месяц, A / B / C | Экономия в месяц, A / B / C | Чистый эффект в месяц, A / B / C |")
    s.append("|---|---|---|---|---|---|---|---|")
    for tag, label in (("low", "Низкий"), ("high", "Высокий")):
        r = h[tag]
        s.append(f"| {label} | {fmt(r['hourly'], 0)} ₽ | {r['minutes']:.0f} | {fmt(r['human_per_dialog'], 0)} ₽ | "
                 f"{fmt(r['saving_per_dialog'], 2)} ₽ | "
                 + " / ".join(fmt(r[L]['hours'], 0) for L in Ls) + " ч | "
                 + " / ".join(fmt(r[L]['saving'], 0) for L in Ls) + " ₽ | "
                 + " / ".join(fmt(r[L]['net'], 0) for L in Ls) + " ₽ |")
    s.append(f"\nЭкономия = доля без менеджера ({pct(c['closed_share'])}) × минуты диалога × час менеджера. "
             "Диалоги, переданные менеджеру, и время на КП в экономию не входят.")
    s.append("\n### D. Чувствительность (чистый эффект в месяц, низкий / высокий сценарий)\n")
    s.append("| Изменение | ₽ за диалог (модель) | " + " | ".join(load_head(c, i) for i in range(len(Ls))) + " |")
    s.append("|---|---|" + "---|" * len(Ls))
    cases = [("База (замер)", {}, c["measured_rub"]),
             ("Цена модели ×3", {"model_mult": 3.0}, c["measured_rub"] * 3),
             ("Кэш промпта выключен", {"model_rub": c["list_rub"]}, c["list_rub"]),
             ("Диалоги вдвое длиннее (токены ×2, оценка)", {"model_mult": 2.0}, c["measured_rub"] * 2),
             ("Передач менеджеру на 20 п. п. больше", {"closed_delta": -0.20}, c["measured_rub"])]
    for label, extra, mr in cases:
        r = human(c, **kw, **extra)
        s.append(f"| {label} | {fmt(mr, 2)} ₽ | "
                 + " | ".join(f"{fmt(r['low'][L]['net'], 0)} / {fmt(r['high'][L]['net'], 0)} ₽" for L in Ls) + " |")
    s.append("\n### E. Точка безубыточности\n")
    s.append("| Сценарий | Экономия на диалог | Диалогов в месяц, чтобы окупить сервер | "
             + " | ".join(f"Мин. доля без менеджера при {LOAD_NAMES[i]} ({fmt(L, 0)})" for i, L in enumerate(Ls)) + " |")
    s.append("|---|---|---|" + "---|" * len(Ls))
    for tag, label in (("low", "Низкий"), ("high", "Высокий")):
        r = h[tag]
        s.append(f"| {label} | {fmt(r['saving_per_dialog'], 2)} ₽ | {fmt(r['break_even_dialogs'], 0)} | "
                 + " | ".join(pct(max(0.0, r[L]['break_even_closed'])) for L in Ls) + " |")
    s.append("\n### F. Другие контуры модели (те же токены на диалог)\n")
    s.append(cost_table_md(c).split("\n\n")[0])
    gpu = args.gpu_rub_month
    s.append(f"\nСвоя модель на арендованном GPU: {fmt(gpu, 0)} ₽ в месяц за сервер при любой нагрузке, то есть "
             + ", ".join(f"{fmt(gpu / L, 2)} ₽ за диалог при {LOAD_NAMES[i]}" for i, L in enumerate(Ls))
             + f" (оценка). Модель через API при {fmt(Ls[-1], 0)} диалогах: {fmt(c['measured_rub'] * Ls[-1], 0)} ₽ в месяц.")
    s.append(f"\nКоманда: `make docs` (или `tools/cost_sheet.py --usd-rub {c['usd_rub']} --economics` с ценами из "
             f"`tools/Makefile.inc`).")
    return "\n".join(s)


def form_section4(c: dict, args) -> str:
    """Section 4 of docs/FORM.md (about 1,100 characters), every number from this run."""
    Ls = c["loads"]
    h = human(c, **_hkw(args))
    k = {L: load_costs(c, L) for L in Ls}
    lo, hi = h["low"], h["high"]
    closed = c["closed_share"] or 0.0
    tokens_day = " / ".join(tok(k[L]["tin_day"]) for L in Ls)
    model_day = " / ".join(fmt(k[L]["model_day"], 2) for L in Ls)
    month = " / ".join(fmt(k[L]["total_month"], 0) for L in Ls)
    year = " / ".join(rub(k[L]["total_year"]) for L in Ls)
    hours = " / ".join(f"{fmt(lo[L]['hours'], 0)}-{fmt(hi[L]['hours'], 0)}" for L in Ls)
    saving = " / ".join(rub_range(lo[L]["saving"], hi[L]["saving"]) for L in Ls)
    total_day = " / ".join(fmt(k[L]["total_day"], 0) for L in Ls)
    return (
        f"Единица: 1 диалог клиента. Замер на {c['n_dialogs']} диалогах eval: модель {fmt(c['measured_rub'], 2)} ₽ "
        f"за диалог (счёт OpenRouter с кэшем промпта, без кэша {fmt(c['list_rub'], 2)} ₽), "
        f"{tok(c['tokens_in_per_dialog'])} токенов на вход. Сервер 2 vCPU / 4 ГБ {fmt(c['server_rub_month'], 0)} ₽ "
        f"в месяц.\n\n"
        f"Диалогов в месяц: A {fmt(Ls[0], 0)} (~500 в чат за полгода, кик-офф), B {fmt(Ls[1], 0)} "
        f"(карточка), C {fmt(Ls[2], 0)} (~500 в день, слайд). В день A / B / C: токены {tokens_day}, модель "
        f"{model_day} ₽, с сервером {total_day} ₽. Модель + сервер: {month} ₽ в месяц, {year} в год.\n\n"
        f"База заказчика: 500 × 30 минут = 250 часов за полгода. Агент закрывает без менеджера {pct(closed)} "
        f"диалогов и освобождает {hours} часов в месяц (15-30 минут на диалог), экономия {saving} в месяц "
        f"(час менеджера {fmt(lo['hourly'], 0)}-{fmt(hi['hourly'], 0)} ₽, наше допущение). При A главное не деньги, "
        f"а ответ за секунды вместо 2 минут и круглосуточно.\n\n"
        f"Потолок: 59 % позиций фида без цены, такие диалоги уходят менеджеру с готовой сводкой. "
        f"Расчёт: docs/ECONOMICS.md.")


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
    run = json.loads(Path(args.run).read_text())
    models = load_models(Path(args.models))
    jsonl = Path(args.run_jsonl) if args.run_jsonl else (ROOT / run["jsonl"] if run.get("jsonl") else None)
    per, kp_share = (dialog_usage(jsonl) if jsonl and jsonl.exists() else (None, None))
    c = compute(run, models, args.usd_rub, eval_usd_rub=args.eval_usd_rub, per=per, kp_share=kp_share,
                db=Path(args.dialogs_db) if args.dialogs_db else None, extra=parse_extra(args.extra_price),
                server_rub=args.server_rub_month, skip=tuple(args.skip_preset or ()),
                loads=(args.load_a, args.load_b, args.load_c), days_month=args.days_month)
    c["gpu_rub_month"] = args.gpu_rub_month
    if args.stats_url:
        st = fetch_stats(args.stats_url, args.manager_token or "")
        active = st.get("dialogs", 0)
        c["stand"] = {"dialogs": active, "avg_cost_rub_per_dialog": st.get("avg_cost_rub_per_dialog"),
                      "closed_without_manager": st.get("closed_without_manager"),
                      "handoff_share": st.get("handoff_share")}
    return c


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--usd-rub", type=float, required=True,
                   help="RUB per 1 USD: the official rate of ЦБ РФ for the date (cell I3 asks for 26.11.2026). "
                        "Source: https://www.cbr.ru/currency_base/daily/ or "
                        "https://www.cbr.ru/scripts/XML_daily.asp?date_req=26/11/2026")
    p.add_argument("--run", default=str(ROOT / "eval" / "last_run.json"), help="eval summary JSON")
    p.add_argument("--run-jsonl", help="per-case JSONL of the run (default: the `jsonl` field of the summary)")
    p.add_argument("--dialogs-db", default=str(ROOT / "var" / "dialogs.sqlite"),
                   help="dialogs database with the `steps` table, for the split by step")
    p.add_argument("--models", default=str(ROOT / "app" / "agent" / "models.yaml"))
    p.add_argument("--eval-usd-rub", type=float,
                   help="rate that the eval used for cost_rub (default: `usd_rub` in the run, else "
                        "usd_rub_default of models.yaml)")
    p.add_argument("--template", default=str(DEFAULT_TEMPLATE), help="organizer's xlsx template")
    p.add_argument("--out", default=str(DEFAULT_OUT), help="filled xlsx")
    p.add_argument("--server-rub-month", type=float, default=SERVER_RUB_MONTH,
                   help="monthly price of one 2 vCPU / 4 GB server, RUB (docs/ECONOMICS.md)")
    p.add_argument("--gpu-rub-month", type=float, default=GPU_RUB_MONTH,
                   help="monthly price of one GPU server for an open-weight model, RUB (estimate)")
    p.add_argument("--load-a", type=int, default=LOAD_A,
                   help="load A, dialogs per month: ~500 chat requests per half-year (owner at the kick-off)")
    p.add_argument("--load-b", type=int, default=LOAD_B,
                   help="load B, dialogs per month: 1000-2000 a month in all channels (task card)")
    p.add_argument("--load-c", type=int, default=LOAD_C,
                   help="load C, dialogs per month: ~500 a day (task slide) x 30")
    p.add_argument("--days-month", type=float, default=DAYS_MONTH, help="days per month for the per-day numbers")
    p.add_argument("--salary-low", type=float, default=SALARY_LOW)
    p.add_argument("--salary-high", type=float, default=SALARY_HIGH)
    p.add_argument("--employer-tax", type=float, default=EMPLOYER_TAX)
    p.add_argument("--hours-month", type=float, default=HOURS_MONTH)
    p.add_argument("--extra-price", action="append", metavar="NAME=IN:OUT:CUR",
                   help="a price-list model not in models.yaml, prices per 1M tokens, CUR = RUB or USD")
    p.add_argument("--skip-preset", action="append", metavar="NAME",
                   help="leave a models.yaml preset out of the table (for example a stale price)")
    p.add_argument("--stats-url", help="GET /api/manager/stats of a running stand, for a cross-check")
    p.add_argument("--manager-token", help="X-Manager-Token for --stats-url")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--markdown", action="store_true", help="print only the README cost table")
    g.add_argument("--economics", action="store_true", help="print the tables of docs/ECONOMICS.md")
    g.add_argument("--json", action="store_true", help="print the summary as JSON")
    g.add_argument("--loads", action="store_true", help="print the three-load table (README block LOAD_TABLE)")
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
        fill_template(tpl, Path(args.out), c)
        c["xlsx_rub"] = sheet_total_from_xlsx(Path(args.out))
    if args.json:
        print(json.dumps(c, ensure_ascii=False, indent=1, default=str))
    elif args.markdown:
        print(cost_table_md(c))
    elif args.economics:
        print(economics_md(c, args))
    elif args.loads:
        print(loads_md(c, args))
    elif args.form:
        print(form_section4(c, args))
    else:
        print(f"unit: {c['unit']}; run {c['date']}, {c['n_dialogs']} dialogs, commit {c['commit']}, {c['model']}")
        print(c["split_note"])
        for s in c["sheet"]:
            print(f"  {s['step']}: calls {s['calls']:.3f}, in {s['tokens_in']:.0f}, out {s['tokens_out']:.0f}, "
                  f"{row_rub(s, c['usd_rub']):.4f} RUB (measured {s['measured_rub']:.4f})")
        print(f"price in: list {c['price_in_list']} -> effective {c['price_in_effective']:.5f} per 1M "
              f"(implied cache share {c['implied_cache_share']*100:.1f} %, estimate)")
        xr = c.get("xlsx_rub", c["sheet_rub"])
        dev = (xr / c["measured_rub"] - 1) * 100 if c["measured_rub"] else 0.0
        print(f"check: sheet {xr:.4f} RUB/dialog vs measured {c['measured_rub']:.4f} -> {dev:+.2f} % "
              f"({'OK' if abs(dev) <= 5 else 'FAIL'}, limit 5 %); list price with no cache: {c['list_rub']:.4f}")
        for L in c["loads"]:
            print(f"server: {c['server_rub_per_dialog'][L]:.3f} RUB/dialog at {L} dialogs/month")
        if "stand" in c:
            print(f"stand stats: {c['stand']}")
        print("\n" + "\n".join(comment_lines(c)))
        if not args.no_xlsx:
            print(f"\nwritten: {args.out}")
        print("\n" + cost_table_md(c))
    return 0 if abs(c.get("xlsx_rub", c["sheet_rub"]) - c["measured_rub"]) <= 0.05 * max(c["measured_rub"], 1e-9) \
        else 1


if __name__ == "__main__":
    sys.exit(main())
