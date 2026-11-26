"""Fill the organizer's cost sheet and print the economics tables from the measured eval run.

USAGE
    uv run python tools/cost_sheet.py --usd-rub 79.5
    uv run python tools/cost_sheet.py --usd-rub 79.5 --markdown          # README cost table only
    uv run python tools/cost_sheet.py --usd-rub 79.5 --economics         # all tables of docs/ECONOMICS.md
    uv run python tools/cost_sheet.py --usd-rub 79.5 --json              # machine-readable summary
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
LOADS = (15000, 1500)  # dialogs per month: slide «около 500 обращений к агенту в день» × 30; card 1000-2000/month
CACHE_READ_FACTOR = 0.1  # Anthropic prompt-cache read price = 0.1 × input price; used only for the implied share

# Assumptions for docs/ECONOMICS.md. Each one has a source in that file; change them with the CLI flags.
SERVER_RUB_MONTH = 5480.0      # Timeweb Cloud MSK Ultra 50: 2 vCPU, 4 GB, 50 GB NVMe (timeweb.cloud, 2026-11-26)
GPU_RUB_MONTH = 187200.0       # Cloud.ru 1 x A100 80 GB, 260 RUB/h without VAT x 720 h (estimate, 2026-11-26)
SALARY_LOW, SALARY_HIGH = 70000.0, 120000.0   # RUB per month gross, operator / inside sales in Moscow
EMPLOYER_TAX = 0.302           # insurance contributions 30 % + accident insurance 0.2 %
HOURS_MONTH = 165.0            # 40-hour week, about 1,970 hours a year / 12
MIN_LOW, MIN_HIGH = 15.0, 30.0  # minutes per dialog (task card)
KP_MIN_LOW, KP_MIN_HIGH = 10.0, 20.0  # minutes per КП by hand (task card)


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
            loads: tuple[int, ...] = LOADS) -> dict:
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
        "server_rub_month": server_rub, "loads": list(loads),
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
    L1, L2 = c["loads"]
    srv = c["server_rub_per_dialog"]
    return [
        (f"Запрос = 1 диалог клиента (от 1-го сообщения до подбора или передачи менеджеру). Замер: eval "
         f"{c['date'][:10]}, {c['n_dialogs']} диалогов, commit {c['commit']}, {c['model']}, стоимость из "
         f"usage.cost OpenRouter. Сводку старых реплик делает код, отдельного вызова модели нет."),
        (f"Цена входа эффективная: {fmt(c['price_in_effective'], 4)} $ за 1 млн (прайс {fmt(c['price_in_list'], 2)} $, "
         f"кэш промпта ≈{c['implied_cache_share']*100:.0f} %, оценка). Сервер 2 vCPU/4 ГБ "
         f"{fmt(c['server_rub_month'], 0)} ₽/мес: {fmt(srv[L1], 2)} ₽/диалог при {fmt(L1, 0)} диал./мес, "
         f"{fmt(srv[L2], 2)} ₽ при {fmt(L2, 0)}. Стенд занимает 60 МБ RAM."),
        (f"Цифру двигают: модель и её прайс, доля кэша (без кэша {fmt(c['list_rub'], 2)} ₽/диалог), длина "
         f"диалога, доля передач менеджеру. Расчёт: docs/ECONOMICS.md, tools/cost_sheet.py."),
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


def cost_table_md(c: dict) -> str:
    L1, L2 = c["loads"]
    lines = [f"| Модель | Цена вход / выход за 1 млн | ₽ за диалог | ₽ в месяц, {fmt(L1, 0)} диалогов | "
             f"₽ в месяц, {fmt(L2, 0)} диалогов | Статус |", "|---|---|---|---|---|---|"]
    for t in c["models"]:
        cur = "$" if t["currency"] == "USD" else "₽"
        lines.append(f"| {t['name']} | {fmt(t['price_in'], 2)} / {fmt(t['price_out'], 2)} {cur} | "
                     f"{fmt(t['rub'], 2)} | {fmt(t['month'][L1], 0)} | {fmt(t['month'][L2], 0)} | {t['status']} |")
    srv = c["server_rub_per_dialog"]
    lines.append(f"| Сервер 2 vCPU / 4 ГБ | {fmt(c['server_rub_month'], 0)} ₽ в месяц | "
                 f"{fmt(srv[L1], 2)} / {fmt(srv[L2], 2)} | {fmt(c['server_rub_month'], 0)} | "
                 f"{fmt(c['server_rub_month'], 0)} | прайс |")
    lines.append("")
    lines.append(f"Замер: eval {c['date'][:10]}, {c['n_dialogs']} диалогов, commit `{c['commit']}`, курс "
                 f"{fmt(c['usd_rub'], 4)} ₽/$. Токены на диалог: {fmt(c['tokens_in_per_dialog'], 0)} вход, "
                 f"{fmt(c['tokens_out_per_dialog'], 0)} выход. Расчёт для других моделей: те же токены, прайс без "
                 f"кэша. Команда: `uv run python tools/cost_sheet.py --usd-rub <курс ЦБ> --markdown`.")
    return "\n".join(lines)


def human(c: dict, *, salary=(SALARY_LOW, SALARY_HIGH), tax=EMPLOYER_TAX, hours=HOURS_MONTH,
          minutes=(MIN_LOW, MIN_HIGH), kp_minutes=(KP_MIN_LOW, KP_MIN_HIGH), closed_delta=0.0,
          model_mult=1.0, model_rub=None) -> dict:
    """Low and high scenario of the human cost and the saving per month, for each load."""
    closed = max(0.0, min(1.0, (c["closed_share"] or 0.0) + closed_delta))
    kp = c["kp_share"] or 0.0
    model_rub = (c["measured_rub"] if model_rub is None else model_rub) * model_mult
    out = {}
    for tag, sal, mins, kpm in (("low", salary[0], minutes[0], kp_minutes[0]),
                                ("high", salary[1], minutes[1], kp_minutes[1])):
        hourly = sal * (1 + tax) / hours
        per_dialog_human = mins / 60 * hourly
        saving_per_dialog = closed * per_dialog_human + kp * kpm / 60 * hourly
        hours_per_dialog = closed * mins / 60 + kp * kpm / 60
        res = {"hourly": hourly, "human_per_dialog": per_dialog_human, "saving_per_dialog": saving_per_dialog}
        for L in c["loads"]:
            cost = model_rub * L + c["server_rub_month"]
            res[L] = {"human": per_dialog_human * L, "saving": saving_per_dialog * L, "cost": cost,
                      "hours": hours_per_dialog * L,
                      "net": saving_per_dialog * L - cost}
        margin = saving_per_dialog - model_rub
        res["break_even_dialogs"] = c["server_rub_month"] / margin if margin > 0 else float("inf")
        # without the КП minutes: the share of dialogs closed with no manager that pays for model + server
        res["break_even_closed"] = (model_rub + c["server_rub_month"] / c["loads"][1]) / per_dialog_human
        out[tag] = res
    return out


def economics_md(c: dict, args) -> str:
    L1, L2 = c["loads"]
    kw = dict(salary=(args.salary_low, args.salary_high), tax=args.employer_tax, hours=args.hours_month)
    h = human(c, **kw)
    s = []
    s.append("### A. Измерено (eval)\n")
    s.append("| Показатель | Значение |\n|---|---|")
    for k, v in [("Единица", "1 диалог клиента, от первого сообщения до подбора или передачи менеджеру"),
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
                 ("Доля диалогов с черновиком КП", pct(c['kp_share'])),
                 ("Курс", f"{fmt(c['usd_rub'], 4)} ₽ за 1 $")]:
        s.append(f"| {k} | {v} |")
    s.append("\n### B. Затраты в месяц при двух нагрузках\n")
    s.append(f"| Статья | {fmt(L1, 0)} диалогов (слайд: ~500 в день) | {fmt(L2, 0)} диалогов (карточка: 1000-2000) |")
    s.append("|---|---|---|")
    s.append(f"| Модель | {fmt(c['measured_rub']*L1, 0)} ₽ | {fmt(c['measured_rub']*L2, 0)} ₽ |")
    s.append(f"| Сервер 2 vCPU / 4 ГБ | {fmt(c['server_rub_month'], 0)} ₽ | {fmt(c['server_rub_month'], 0)} ₽ |")
    tot1 = c["measured_rub"] * L1 + c["server_rub_month"]
    tot2 = c["measured_rub"] * L2 + c["server_rub_month"]
    s.append(f"| **Итого** | **{fmt(tot1, 0)} ₽** | **{fmt(tot2, 0)} ₽** |")
    s.append(f"| Итого на 1 диалог | {fmt(tot1/L1, 2)} ₽ | {fmt(tot2/L2, 2)} ₽ |")
    s.append("\n### C. Человек: базовая линия и экономия\n")
    s.append("| Сценарий | Час оператора с взносами | Минут на диалог | Человек, ₽ за диалог | "
             f"Человек в месяц, {fmt(L1, 0)} / {fmt(L2, 0)} | Экономия в месяц, {fmt(L1, 0)} / {fmt(L2, 0)} | "
             f"Чистая экономия, {fmt(L1, 0)} / {fmt(L2, 0)} | Часов освобождается, {fmt(L1, 0)} / {fmt(L2, 0)} |")
    s.append("|---|---|---|---|---|---|---|---|")
    for tag, label, mins in (("low", "Низкий", MIN_LOW), ("high", "Высокий", MIN_HIGH)):
        r = h[tag]
        s.append(f"| {label} | {fmt(r['hourly'], 0)} ₽ | {mins:.0f} | {fmt(r['human_per_dialog'], 0)} ₽ | "
                 f"{fmt(r[L1]['human'], 0)} / {fmt(r[L2]['human'], 0)} ₽ | "
                 f"{fmt(r[L1]['saving'], 0)} / {fmt(r[L2]['saving'], 0)} ₽ | "
                 f"{fmt(r[L1]['net'], 0)} / {fmt(r[L2]['net'], 0)} ₽ | "
                 f"{fmt(r[L1]['hours'], 0)} / {fmt(r[L2]['hours'], 0)} ч |")
    s.append(f"\nЭкономия = доля без менеджера ({pct(c['closed_share'])}) × минуты диалога × час "
             f"+ доля с КП ({pct(c['kp_share'])}) × {KP_MIN_LOW:.0f}-{KP_MIN_HIGH:.0f} минут × час. "
             "Диалоги, переданные менеджеру, в экономию не входят.")
    s.append("\n### D. Чувствительность (чистая экономия в месяц, низкий / высокий сценарий)\n")
    s.append(f"| Изменение | ₽ за диалог (модель) | {fmt(L1, 0)} диалогов | {fmt(L2, 0)} диалогов |")
    s.append("|---|---|---|---|")
    cases = [("База (замер)", {}, c["measured_rub"]),
             ("Цена модели ×3", {"model_mult": 3.0}, c["measured_rub"] * 3),
             ("Кэш промпта выключен", {"model_rub": c["list_rub"]}, c["list_rub"]),
             ("Диалоги вдвое длиннее (токены ×2, оценка)", {"model_mult": 2.0}, c["measured_rub"] * 2),
             ("Передач менеджеру на 20 п. п. больше", {"closed_delta": -0.20}, c["measured_rub"])]
    for label, extra, rub in cases:
        r = human(c, **kw, **extra)
        s.append(f"| {label} | {fmt(rub, 2)} ₽ | {fmt(r['low'][L1]['net'], 0)} / {fmt(r['high'][L1]['net'], 0)} ₽ | "
                 f"{fmt(r['low'][L2]['net'], 0)} / {fmt(r['high'][L2]['net'], 0)} ₽ |")
    s.append("\n### E. Точка безубыточности\n")
    s.append("| Сценарий | Экономия на диалог | Затраты модели на диалог | Диалогов в месяц, чтобы окупить сервер | "
             f"Минимальная доля без менеджера при {fmt(L2, 0)} диалогах (без учёта КП) |")
    s.append("|---|---|---|---|---|")
    for tag, label in (("low", "Низкий"), ("high", "Высокий")):
        r = h[tag]
        s.append(f"| {label} | {fmt(r['saving_per_dialog'], 2)} ₽ | {fmt(c['measured_rub'], 2)} ₽ | "
                 f"{fmt(r['break_even_dialogs'], 0)} | {pct(max(0.0, r['break_even_closed']))} |")
    s.append("\n### F. Другие контуры модели (те же токены на диалог)\n")
    s.append(cost_table_md(c).split("\n\n")[0])
    gpu = args.gpu_rub_month
    s.append(f"\nСвоя модель на арендованном GPU: {fmt(gpu, 0)} ₽ в месяц за сервер при любой нагрузке, то есть "
             f"{fmt(gpu/L1, 2)} ₽ за диалог при {fmt(L1, 0)} и {fmt(gpu/L2, 2)} ₽ при {fmt(L2, 0)} (оценка). "
             f"Модель через API при {fmt(L1, 0)} диалогах: {fmt(c['measured_rub']*L1, 0)} ₽.")
    s.append(f"\nКоманда: `make -f Makefile -f tools/Makefile.inc docs` (или `tools/cost_sheet.py --usd-rub {c["usd_rub"]} --economics` с ценами из `tools/Makefile.inc`).")
    return "\n".join(s)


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
                server_rub=args.server_rub_month, skip=tuple(args.skip_preset or ()))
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
