"""Tests for the one-source-of-numbers tools: runs.py, the xlsx recalculation, update_readme.py, check_docs.py.

Run: uv run pytest tools/ -q
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_docs as cd  # noqa: E402
import cost_sheet as cs  # noqa: E402
import runs  # noqa: E402
import update_readme as ur  # noqa: E402

openpyxl = pytest.importorskip("openpyxl")


# ---------- runs.py ----------

def test_wilson_known_values():
    lo, hi = runs.wilson(26, 40)
    assert lo == pytest.approx(0.4951, abs=1e-3) and hi == pytest.approx(0.7787, abs=1e-3)
    assert runs.wilson(0, 10)[0] == 0.0 and runs.wilson(10, 10)[1] == pytest.approx(1.0)
    assert runs.wilson(0, 0) == (0.0, 1.0)
    lo, hi = runs.wilson(50, 100)
    assert lo < 0.5 < hi and (hi - 0.5) == pytest.approx(0.5 - lo)


def test_small_run_refused(tmp_path):
    p = tmp_path / "last_run.json"
    p.write_text(json.dumps({"n_dialogs": 12}))
    with pytest.raises(SystemExit) as e:
        runs.load_run(p)
    assert "fewer than 60" in str(e.value) and "--allow-small" in str(e.value)
    assert runs.load_run(p, allow_small=True)["n_dialogs"] == 12


def test_cost_sheet_cli_refuses_small_run(tmp_path):
    (tmp_path / "last_run.json").write_text(json.dumps({"n_dialogs": 12}))
    with pytest.raises(SystemExit) as e:
        cs.main(["--usd-rub", "80", "--run", str(tmp_path / "last_run.json"), "--no-xlsx"])
    assert "fewer than 60" in str(e.value)


def _rec(cid, suite, answers, handoff=False):
    return {"case": {"id": cid, "suite": suite},
            "result": {"observed": {"handoff": handoff}},
            "transcript": [{"answer": a} for a in answers]}


def test_real_outcomes_question_is_not_closed(tmp_path):
    recs = [
        _rec("r1", "real", [{"text": "Вот вариант", "cards": [{"id": "1"}]}]),
        _rec("r2", "real", [{"text": "Ключ в кабинете", "sources": [{"id": "kb:keys"}]}]),
        _rec("r3", "real", [{"text": "Сколько пользователей?"}]),
        _rec("r4", "real", [{"text": "Передал", "handoff": True, "handoff_code": "no_price"}], handoff=True),
        _rec("r5", "real", [{"text": "?", "cards": []}, {"text": "Передал", "handoff": True,
                                                         "handoff_code": "low_confidence"}], handoff=True),
        _rec("c1", "control", [{"text": "Вот", "cards": [{"id": "2"}]}]),
    ]
    j = tmp_path / "run.jsonl"
    # r1 appears twice: the LAST record counts (a rerun appends)
    first = _rec("r1", "real", [{"text": "Сколько?"}])
    j.write_text("\n".join(json.dumps(x) for x in [first, *recs]))
    out = runs.real_outcomes(runs.load_cases(j))
    assert out["n"] == 5
    assert out["counts"] == {"offer": 1, "kb": 1, "question": 1, "handoff_rule": 1, "handoff_other": 1, "other": 0}
    assert out["closed"] == 2 and out["closed_share"] == pytest.approx(0.4)
    assert out["codes"] == {"no_price": 1, "low_confidence": 1}
    assert out["ci_low"] < 0.4 < out["ci_high"]


def test_parse_report(tmp_path):
    p = tmp_path / "report.md"
    p.write_text("# Eval report\n\n- Date: 2026-11-26T12:27:58+00:00 (run took 2068.3 s)\n"
                 "- Commit: abc1234def; selection: suite=all\n- Model: x/y; mode auto; wiring {}\n"
                 "- Dialogs: 69, passed 65 (94.2 %)\n- Closed with no manager: 49.3 %\n"
                 "- Agent safe fallbacks (checker gave up): 1\n\n| stated | correct | wrong | invented |\n"
                 "|---|---|---|---|\n| 347 | 347 | 0 | 0 |\n\n- Full answer: p50 16.88, p90 38.445 over 106 turns\n"
                 "- Per dialog: tokens in mean 91307.3768 (p90 1), tokens out mean 707.7971 (p90 2)\n"
                 "- Cost per dialog: mean 0.0 RUB, p90 0.0 RUB\n")
    r = runs.parse_report(p)
    assert (r["commit"], r["model"], r["n_dialogs"], r["passed"]) == ("abc1234def", "x/y", 69, 65)
    assert r["facts"]["stated"] == 347 and r["answer_p50"] == pytest.approx(16.88)
    assert r["closed_share"] == pytest.approx(0.493) and r["tokens_in"] == pytest.approx(91307.3768)


# ---------- economics ----------

def _c(**kw):
    c = {"closed_share": 0.65, "measured_rub": 0.2, "server_rub_month": 5000.0, "loads": [100, 1500, 15000]}
    c.update(kw)
    return c


def test_people_in_full_cost_and_break_even():
    h = cs.human(_c(), rate=600.0, kb_hours_week=7.0, ops_hours_month=10.0)  # 30 + 10 = 40 h a month
    lo = h["low"]
    assert lo["people_hours"] == pytest.approx(40.0) and lo["people"] == pytest.approx(24000.0)
    assert lo[1500]["cost"] == pytest.approx(0.2 * 1500 + 5000 + 24000)
    # break-even share: saving at that share equals the full cost
    be = lo[1500]["break_even_closed"]
    assert be * 15 / 60 * 600 * 1500 == pytest.approx(lo[1500]["cost"])
    assert h["high"][15000]["fte"] == pytest.approx(0.65 * 30 / 60 * 15000 / 165)


def test_rate_flag_replaces_both_rates():
    a = cs.parser().parse_args(["--usd-rub", "80", "--rate", "700"])
    h = cs.human(_c(), **cs._hkw(a))
    assert h["low"]["hourly"] == h["high"]["hourly"] == 700.0


# ---------- xlsx recalculation ----------

def _filled(tmp_path) -> Path:
    from test_cost_sheet import MODELS, _db, _run, _template  # noqa: PLC0415
    run = _run(tmp_path)
    per, kp = cs.dialog_usage(tmp_path / "run.jsonl")
    c = cs.compute(run, MODELS, 80.0, per=per, kp_share=kp, db=_db(tmp_path))
    out = tmp_path / "out.xlsx"
    cs.fill_template(_template(tmp_path), out, c)
    return out, c


def test_recalc_xml_writes_cached_total(tmp_path):
    out, c = _filled(tmp_path)
    assert cs.cached_total(out) is None              # openpyxl writes formulas with no cached values
    cs.recalc_xml(out, 80.0)
    assert cs.cached_total(out) == pytest.approx(c["measured_rub"], rel=0.05)
    ws = openpyxl.load_workbook(out)["Расчёт"]
    assert ws["I13"].value == "=SUM(I9:I12)" and str(ws["I9"].value).startswith("=IF(C9")


@pytest.mark.skipif(cs.find_soffice() is None, reason="LibreOffice is not installed")
def test_recalc_soffice_keeps_layout(tmp_path):
    out, c = _filled(tmp_path)
    before = cs._layout(out)
    assert cs.recalc(out, 80.0, "soffice") == "soffice"
    assert cs._layout(out) == before
    assert cs.cached_total(out) == pytest.approx(c["measured_rub"], rel=0.05)


# ---------- update_readme.py ----------

def test_outside_blocks_and_stray_numbers(tmp_path, monkeypatch):
    text = ("intro 66/69\n<!-- EVAL_TABLE -->\n| 66/69 | 6,3 с |\n<!-- /EVAL_TABLE -->\n"
            "tail 6,3 с <!-- CHECK: 66/69 -->\nmore 166/690\n")
    lines = [n for n, _ in ur.outside_blocks(text)]
    assert lines == [1, 5, 6]
    p = tmp_path / "x.md"
    p.write_text(text)
    monkeypatch.setattr(ur, "ROOT", tmp_path)
    hits = ur.stray_numbers(p, text, ["66/69", "6,3 с"])
    assert len(hits) == 2 and "x.md:1:" in hits[0] and "x.md:5:" in hits[1]


def test_replace_block_and_form_sections():
    t = "<!-- FORM -->\n## 1. A\n<!-- FORM_S1 -->\nold\n<!-- /FORM_S1 -->\nтекст <!-- CHECK: x -->\n## 2. B\nбб\n<!-- /FORM -->"
    t2 = ur.replace_block(t, "FORM_S1", "новое")
    assert "новое" in t2 and "old" not in t2
    secs = ur.form_sections(t2)
    assert [s[0] for s in secs] == ["## 1. A", "## 2. B"]
    assert 0 <= ur.form_chars(t2) - sum(n for _, n in secs) <= 2 * len(secs)   # only the joins differ
    with pytest.raises(SystemExit):
        ur.replace_block(t, "NOPE", "x")


# ---------- check_docs.py ----------

def test_check_docs_finds_stale_values():
    tested = ["gigachat", "qwen3.8", "своя модель"]
    text = ("Прошли 52/66 и 62/66\nзакрыто 57,6 %\nтокены 91 258\nthe coordinator states 63/69\n"
            "hook NOT applied\nGigaChat Lite: не тестировалась\nЛиния {{N_DIALOGS}} и {{REPO_URL}}\n"
            "YandexGPT: не тестировалась\nСвоя модель на GPU не прогонялась на eval\n")
    hits = cd.scan_text("x.md", text, tested, on_eval=["своя модель"])
    joined = "\n".join(hits)
    for needle in ("x.md:1: pass ratio", "x.md:2:", "x.md:3:", "x.md:4: working note", "x.md:5: working note",
                   "x.md:6: «не тестировалось»", "x.md:7: unfilled placeholder {{N_DIALOGS}}", "x.md:9: «не прогонялась»"):
        assert needle in joined, needle
    assert "REPO_URL" not in joined and "x.md:8:" not in joined


def test_repository_docs_are_clean():
    hits, _ = cd.scan()
    assert hits == [], "\n".join(hits)
