"""Tests for tools/cost_sheet.py on a tiny fake run. Run: uv run pytest tools/"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cost_sheet as cs  # noqa: E402

openpyxl = pytest.importorskip("openpyxl")

MODELS = {
    "usd_rub_default": 80.0,
    "presets": {
        "main": {"model": "vendor/main", "price_in": 0.10, "price_out": 0.50, "currency": "USD", "tested": True},
        "alt": {"model": "vendor/alt", "price_in": 0.05, "price_out": 0.25, "currency": "USD", "tested": False},
        "ru": {"model": "ru-model", "price_in": 200.0, "price_out": 200.0, "currency": "RUB", "tested": False},
        "free": {"model": "vendor/free", "price_in": 0.0, "price_out": 0.0, "currency": "USD", "tested": True},
    },
}

# Two dialogs. d1: 3 calls = 1 tool call + 1 rejected answer + 1 final. d2: 1 call = final only (no steps).
# Cost in RUB at the eval rate 80; list price would give more, because of the prompt cache.
D1 = {"calls": 3, "tokens_in": 30000, "tokens_out": 600, "cost_rub": 0.12}
D2 = {"calls": 1, "tokens_in": 10000, "tokens_out": 200, "cost_rub": 0.04}


def _run(tmp: Path) -> dict:
    lines = [
        {"case": {"id": "a"}, "result": {"observed": {"kp": True}},
         "transcript": [{"done": {"dialog_id": "d1", "usage": {"calls": 2, "tokens_in": 20000, "tokens_out": 400,
                                                               "cost_rub": 0.08}}},
                        {"done": {"dialog_id": "d1", "usage": {"calls": 1, "tokens_in": 10000, "tokens_out": 200,
                                                               "cost_rub": 0.04}}}]},
        {"case": {"id": "b"}, "result": {"observed": {"kp": False}},
         "transcript": [{"done": {"dialog_id": "d2", "usage": D2}}]},
    ]
    (tmp / "run.jsonl").write_text("\n".join(json.dumps(x) for x in lines))
    run = {"date": "2026-11-26T09:00:00+00:00", "commit": "abc123", "model": "vendor/main", "n_dialogs": 2,
           "usd_rub": 80.0, "passed": 1,
           "pass_rate": 0.5, "closed_without_manager_share": 0.5, "jsonl": str(tmp / "run.jsonl"),
           "per_dialog": {"cost_rub_mean": 0.08, "cost_rub_p90": 0.12, "turns_mean": 1.5},
           "totals": {"tokens_in": 40000, "tokens_out": 800, "cost_rub": 0.16, "llm_calls": 4},
           "facts": {"stated": 3, "correct": 3, "wrong": 0, "invented": 0},
           "time_s": {"answer_p50": 5.0, "answer_p90": 9.0}}
    (tmp / "last_run.json").write_text(json.dumps(run))
    return run


def _db(tmp: Path) -> Path:
    p = tmp / "dialogs.sqlite"
    con = sqlite3.connect(p)
    con.execute("CREATE TABLE steps (dialog_id TEXT, tool TEXT, tokens_in INT, tokens_out INT, cost_rub REAL)")
    con.executemany("INSERT INTO steps VALUES (?,?,?,?,?)", [
        ("d1", "catalog_search", 10000, 100, 0.03),
        ("d1", "line_variants", 0, 0, 0.0),        # second tool of the same batch: no tokens
        ("d1", "checker", 10000, 300, 0.05),
    ])
    con.commit()
    con.close()
    return p


def _template(tmp: Path) -> Path:
    """A copy of the organizer's layout: yellow inputs, the formula in I9:I12, the total in I13."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Расчёт"
    for i in range(9, 13):
        ws[f"I{i}"] = (f'=IF(C{i}="","",IF(AND(H{i}="$",$I$3=""),"впишите курс $",'
                       f'C{i}*(D{i}*F{i}+E{i}*G{i})/1000000*IF(H{i}="$",$I$3,1)))')
    ws["I13"] = "=SUM(I9:I12)"
    p = tmp / "template.xlsx"
    wb.save(p)
    return p


def test_split_rows_sum_to_totals(tmp_path):
    run = _run(tmp_path)
    per, kp = cs.dialog_usage(tmp_path / "run.jsonl")
    rows, note = cs.split_rows(run, per, _db(tmp_path))
    by = {r["step"][:5]: r for r in rows}
    assert "steps table" in note
    assert sum(r["calls"] for r in rows) == 4
    assert sum(r["tokens_in"] for r in rows) == 40000
    assert by["Выбор"]["calls"] == 1 and by["Ответ"]["calls"] == 1 and by["Финал"]["calls"] == 2
    assert kp == 0.5


def test_no_db_gives_one_total_row(tmp_path):
    run = _run(tmp_path)
    per, _ = cs.dialog_usage(tmp_path / "run.jsonl")
    rows, note = cs.split_rows(run, per, tmp_path / "missing.sqlite")
    assert len(rows) == 1 and rows[0]["calls"] == 4 and "one row" in note


def test_mismatched_log_falls_back(tmp_path):
    run = _run(tmp_path)
    per, _ = cs.dialog_usage(tmp_path / "run.jsonl")
    db = _db(tmp_path)
    con = sqlite3.connect(db)
    con.executemany("INSERT INTO steps VALUES (?,?,?,?,?)", [("d2", "pick_offer", 99999, 1, 1.0)] * 3)
    con.commit()
    con.close()
    rows, note = cs.split_rows(run, per, db)
    assert len(rows) == 1 and "does not match" in note


def test_effective_price_reproduces_measured_cost(tmp_path):
    run = _run(tmp_path)
    per, kp = cs.dialog_usage(tmp_path / "run.jsonl")
    c = cs.compute(run, MODELS, 90.0, per=per, kp_share=kp, db=_db(tmp_path))
    # billed USD = 0.16 / 80 = 0.002; output at list = 800 * 0.5 / 1e6 = 0.0004; effective in = 0.0016 / 0.04M
    assert c["price_in_effective"] == pytest.approx(0.04)
    assert c["measured_rub"] == pytest.approx(0.08 / 80 * 90)
    assert c["sheet_rub"] == pytest.approx(c["measured_rub"], rel=0.05)
    assert c["check_ok"]
    assert c["list_rub"] > c["measured_rub"]
    assert 0 < c["implied_cache_share"] < 1


def test_model_table_marks_and_skips(tmp_path):
    run = _run(tmp_path)
    c = cs.compute(run, MODELS, 80.0)
    names = [t["name"] for t in c["models"]]
    assert not any(n.startswith("free") for n in names)
    alt = next(t for t in c["models"] if t["name"] == "alt")
    assert "на eval не прогонялась" in alt["status"] and "короткий" not in alt["status"]
    assert not any(t["name"] == "main" for t in c["models"])   # the measured preset is in the measured table
    ru = next(t for t in c["models"] if t["name"] == "ru")
    assert ru["rub"] == pytest.approx((20000 * 200 + 400 * 200) / 1e6)  # RUB price, no rate
    assert alt["month"][15000] == pytest.approx(alt["rub"] * 15000)


def test_fill_template_keeps_formulas(tmp_path):
    run = _run(tmp_path)
    per, kp = cs.dialog_usage(tmp_path / "run.jsonl")
    c = cs.compute(run, MODELS, 80.0, per=per, kp_share=kp, db=_db(tmp_path))
    out = tmp_path / "out.xlsx"
    cs.fill_template(_template(tmp_path), out, c)
    ws = openpyxl.load_workbook(out)["Расчёт"]
    assert ws["I3"].value == 80.0
    assert ws["I9"].value.startswith("=IF(C9")
    assert ws["I13"].value == "=SUM(I9:I12)"
    assert ws["H9"].value == "$" and ws["C12"].value is None
    assert all(ws[f"A{i}"].value for i in (17, 18, 19))
    assert cs.sheet_total_from_xlsx(out) == pytest.approx(c["measured_rub"], rel=0.05)


def test_cli_and_markdown(tmp_path, capsys):
    _run(tmp_path)
    rc = cs.main(["--usd-rub", "80", "--run", str(tmp_path / "last_run.json"), "--dialogs-db",
                  str(_db(tmp_path)), "--template", str(_template(tmp_path)), "--out", str(tmp_path / "o.xlsx"),
                  "--models", str(_models(tmp_path)), "--markdown", "--allow-small", "--no-alts", "--recalc", "none"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "| Модель |" in out and "C (15 000)" in out


def test_economics_runs(tmp_path, capsys):
    _run(tmp_path)
    rc = cs.main(["--usd-rub", "80", "--run", str(tmp_path / "last_run.json"), "--no-xlsx",
                  "--models", str(_models(tmp_path)), "--economics", "--allow-small", "--no-alts"])
    assert rc == 0
    out = capsys.readouterr().out
    for head in ("### A.", "### B.", "### C.", "### D.", "### E.", "### F.", "### G.", "### H."):
        assert head in out


def test_usd_rub_required():
    with pytest.raises(SystemExit):
        cs.parser().parse_args([])


def _models(tmp: Path) -> Path:
    import yaml  # noqa: PLC0415
    p = tmp / "models.yaml"
    p.write_text(yaml.safe_dump(MODELS))
    return p


def _args(**kw):
    a = cs.parser().parse_args(["--usd-rub", "80", "--no-xlsx"])
    for k, v in kw.items():
        setattr(a, k, v)
    return a


def test_three_loads_default(tmp_path):
    c = cs.compute(_run(tmp_path), MODELS, 80.0)
    assert c["loads"] == [83, 1500, 15000]
    assert all(set(t["month"]) == {83, 1500, 15000} for t in c["models"])


def test_load_costs_per_day_and_year(tmp_path):
    c = cs.compute(_run(tmp_path), MODELS, 80.0, server_rub=3000.0)
    k = cs.load_costs(c, 15000)
    assert k["dialogs_day"] == pytest.approx(500)
    assert k["tin_day"] == pytest.approx(20000 * 500)          # 20 000 input tokens per dialog
    assert k["model_day"] == pytest.approx(c["measured_rub"] * 500)
    assert k["total_month"] == pytest.approx(c["measured_rub"] * 15000 + 3000)
    assert k["total_year"] == pytest.approx(k["total_month"] * 12)


def test_human_uses_closed_share_only(tmp_path):
    c = cs.compute(_run(tmp_path), MODELS, 80.0)
    h = cs.human(c, salary=(165.0, 165.0), tax=0.0, hours=165.0)   # 1 RUB per hour
    assert h["high"][83]["hours"] == pytest.approx(0.5 * 30 / 60 * 83)
    assert h["low"][1500]["saving"] == pytest.approx(0.5 * 15 / 60 * 1500)


def test_owner_baseline_text(tmp_path):
    c = cs.compute(_run(tmp_path), MODELS, 80.0)
    t = cs.owner_md(c)
    assert "500 запросов × 30 минут = 250 часов" in t
    assert "62-125 часов за полгода" in t   # 50 % of 125-250 hours, 62.5 rounds half to even


def test_loads_table_and_form(tmp_path):
    run = _run(tmp_path)
    run["time_s"].update({"first_work_event_p50": 1.8})
    c = cs.compute(run, MODELS, 80.0)
    md = cs.loads_md(c, _args())
    assert md.count("\n|") >= 10 and "токены" in md.lower() and "в год" in md and "Полная стоимость" in md
    assert "первый шаг агента виден клиенту через 1,8 с" in md
    f = cs.form_section4(c, _args())
    assert 700 < len(f) < 1900
    assert "{{" not in f and "500 × 30 минут = 250 часов" in f


def test_rub_range_one_unit():
    assert cs.rub_range(6602, 22635) == "6,6-23 тыс. ₽"
    assert cs.rub_range(1.19e6, 4.09e6) == "1,2-4,1 млн ₽"


def test_form_chars_skips_comments():
    import update_readme as ur  # noqa: PLC0415
    text = "x\n<!-- FORM -->\n## 1\nабв <!-- CHECK: y -->\n<!-- /FORM -->\nтут нет"
    assert ur.form_chars(text) == len("## 1\nабв")


def test_cache_rows_show_list_price_and_keep_the_total(tmp_path):
    run = _run(tmp_path)
    tot = run["totals"]
    # billed = new input and output at list + cached input at 0.1 × list, in eval RUB (rate 80)
    cached = int(tot["tokens_in"] * 0.8)
    pin, pout = MODELS["presets"][next(iter(MODELS["presets"]))]["price_in"], None
    c0 = cs.compute(run, MODELS, 80.0)
    pin, pout = c0["price_in_list"], c0["price_out_list"]
    usd = ((tot["tokens_in"] - cached) * pin + cached * pin * 0.1 + tot["tokens_out"] * pout) / 1e6
    run = {**run, "totals": {**tot, "cost_rub": usd * 80.0},
           "per_dialog": {**run["per_dialog"], "cost_rub_mean": usd * 80.0 / run["n_dialogs"]}}
    c = cs.compute(run, MODELS, 80.0, eval_usd_rub=80.0, tokens_cached=cached)
    assert c["cache_rows"] and len(c["sheet"]) == 2
    assert c["sheet"][0]["price_in"] == pin and c["sheet"][1]["price_in_formula"] == "=F9*0.1"
    assert c["sheet_rub"] == pytest.approx(c["measured_rub"], rel=1e-6)
    out = tmp_path / "out.xlsx"
    cs.fill_template(_template(tmp_path), out, c)
    assert cs.sheet_total_from_xlsx(out) == pytest.approx(c["measured_rub"], rel=1e-4)
    cs.recalc_xml(out, 80.0)
    assert cs.cached_total(out) == pytest.approx(c["measured_rub"], rel=1e-4)


def test_gpus_needed_formula():
    q = cs.gpus_needed(15000, 6.33)
    assert q["per_hour"] == pytest.approx(100.0)
    assert q["load"] == pytest.approx(100 * 6.33 * cs.GPU_S_PER_CALL / 3600)
    assert q["n"] == 2 and q["rho"] <= cs.RHO_TARGET
    assert cs.gpus_needed(83, 6.33)["n"] == 1


def test_rf_and_capacity_tables(tmp_path):
    c = cs.compute(_run(tmp_path), MODELS, 80.0)
    c["alts"] = []
    md = cs.rf_md(c, _args())
    assert "Чистый эффект" in md and "Окупаемость" in md and "Вывод по нагрузкам" in md
    cap = cs.capacity_md(c)
    assert "закон Литтла" in cap and cap.count("\n|") >= 2
