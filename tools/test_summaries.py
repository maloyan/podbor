"""Tests for eval/summaries/ and tools/summarize_run.py: no chat text in git, the docs build without eval/runs/.

Run: uv run pytest tools/ -q
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cost_sheet as cs  # noqa: E402
import summarize_run as sr  # noqa: E402

ROOT = sr.ROOT
SUMMARIES = sorted((ROOT / "eval" / "summaries").glob("*.json"))
CITED = {Path(a["summary"]).name for a in cs.ALT_RUNS}


def _strings(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield k
            yield from _strings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _strings(v)
    elif isinstance(obj, str):
        yield obj


def test_cited_summaries_exist():
    names = {p.name for p in SUMMARIES}
    assert CITED <= names
    run = json.loads((ROOT / "eval" / "last_run.json").read_text())
    assert cs.summary_path(run).name in names


@pytest.mark.parametrize("path", SUMMARIES, ids=lambda p: p.name)
def test_summary_holds_no_chat_text(path):
    s = json.loads(path.read_text())
    for x in _strings(s):
        assert len(x) <= 120, f"string of {len(x)} characters: {x[:60]}"
        assert not sr.re.search(r"[А-Яа-яЁё]+[\s,.:;!?-]+[А-Яа-яЁё]+", x), f"Cyrillic phrase: {x[:60]}"
    assert sr.leaks(s) == []


def test_leak_guard_catches_text():
    assert sr.leaks({"a": "x" * 121})
    assert sr.leaks({"failed": [{"case_id": "нужен антивирус на пятьдесят мест"}]})
    assert sr.leaks({"cust-1": 1, "codes": {"no_price": 3}}) == []


def test_summary_numbers_and_fields():
    recs = [
        {"case": {"id": "r-1", "suite": "real"},
         "transcript": [{"answer": {"cards": [{"offer_id": "1"}], "text": "x"}, "t_answer_ms": 2000,
                         "t_first_work_ms": 100, "done": {"usage": {"calls": 2, "tokens_in": 10, "tokens_out": 1,
                                                                    "cost_rub": 0.5}}}],
         "result": {"case_id": "r-1", "suite": "real", "passed": True, "expected_kinds": ["offer"],
                    "facts": {"stated": 2, "correct": 2, "wrong": 0, "invented": 0},
                    "checks": {"facts": {"ok": True}}, "observed": {"kp": True}, "closed_without_manager": True}},
        {"case": {"id": "r-2", "suite": "real"},
         "transcript": [{"answer": {"handoff": True, "handoff_code": "no_price", "text": "y"}, "t_answer_ms": 4000,
                         "done": {"usage": {"calls": 1, "tokens_in": 20, "tokens_out": 3, "cost_rub": 0.25}}}],
         "result": {"case_id": "r-2", "suite": "real", "passed": False, "expected_kinds": ["offer"],
                    "facts": {"stated": 1, "correct": 0, "wrong": 1, "invented": 0},
                    "checks": {"facts": {"ok": False}, "kind": {"ok": None}}, "observed": {}}},
    ]
    s = sr.summarize(recs, run_id="t", provider="openrouter", model="m", date="d", commit="c", eval_usd_rub=80.0,
                     source="t.jsonl")
    assert (s["n_dialogs"], s["passed"]) == (2, 1)
    assert s["facts"] == {"stated": 3, "correct": 2, "wrong": 1, "invented": 0}
    assert s["pass_by_check"]["facts"] == {"n": 2, "passed": 1, "failed": 1, "not_checkable": 0}
    assert s["pass_by_check"]["kind"]["not_checkable"] == 1
    assert s["time_s"]["answer_p50"] == 3.0
    assert s["per_dialog"]["cost_rub_mean"] == 0.375 and s["cost_per_dialog"]["usd"] == round(0.375 / 80, 6)
    assert s["llm_calls_per_turn"] == 1.5
    assert s["handoffs_by_code"] == {"no_price": 1}
    assert s["real"]["closed"] == 1 and s["kp_share"] == 0.5
    assert s["failed"] == [{"case_id": "r-2", "suite": "real", "checks": ["facts"]}]
    assert sr.leaks(s) == []


# The same arguments as `make docs` (tools/Makefile.inc).
ARGS = ["--usd-rub", "82.3130", "--skip-preset", "yandexgpt-lite", "--skip-preset", "gigachat-lite",
        "--extra-price", "YandexGPT Pro 5.1=655.74:655.74:RUB", "--extra-price",
        "Alice AI LLM Flash=81.97:163.93:RUB", "--extra-price", "GigaChat Lite=53.28:53.28:RUB"]


def fresh_clone(tmp_path: Path) -> Path:
    """A copy of the files a clone has: no eval/runs/, eval/cache/, var/, data/ files, .env, .venv."""
    dst = tmp_path / "product"

    def ignore(d, names):
        here = Path(d).resolve()
        drop = {".venv", "var", ".env", ".git", "__pycache__", ".pytest_cache", "node_modules"}
        if here == ROOT / "eval":
            drop |= {"runs", "cache"}
        if here == ROOT:
            drop |= {"data"}
        return [n for n in names if n in drop]

    shutil.copytree(ROOT, dst, ignore=ignore)
    return dst


def test_docs_build_on_a_fresh_clone(tmp_path):
    """Copy the tree WITHOUT eval/runs/, var/ and .env, then run the docs check there: the blocks must not change."""
    dst = fresh_clone(tmp_path)
    assert not (dst / "eval" / "runs").exists()
    r = subprocess.run([sys.executable, str(dst / "tools" / "update_readme.py"), "--check", *ARGS],
                       capture_output=True, text=True, cwd=dst, env={"PATH": "/usr/bin:/bin"})
    assert r.returncode == 0, r.stdout + r.stderr
    assert "up to date" in r.stdout
    r = subprocess.run([sys.executable, str(dst / "tools" / "check_docs.py")], capture_output=True, text=True,
                       cwd=dst, env={"PATH": "/usr/bin:/bin"})
    assert r.returncode == 0, r.stdout + r.stderr


def test_changed_summary_number_fails_the_docs_check(tmp_path):
    dst = fresh_clone(tmp_path)
    p = dst / "eval" / "summaries" / Path(cs.ALT_RUNS[0]["summary"]).name
    s = json.loads(p.read_text())
    s["passed"] -= 1
    p.write_text(json.dumps(s, ensure_ascii=False, indent=1) + "\n")
    r = subprocess.run([sys.executable, str(dst / "tools" / "update_readme.py"), "--check", *ARGS],
                       capture_output=True, text=True, cwd=dst, env={"PATH": "/usr/bin:/bin"})
    assert r.returncode == 1 and "out of date" in r.stdout


def test_turn_calls_split_and_unlogged_runs():
    recs = [{"transcript": [
        {"done": {"usage": {"calls": 0, "tokens_in": 0}, "path": "fast_refuse", "prefetch": []}},
        {"done": {"usage": {"calls": 1, "tokens_in": 10, "tokens_cached": 8}, "path": "one_call",
                  "prefetch": ["catalog_search"]}},
        {"done": {"usage": {"calls": 3, "tokens_in": 30, "tokens_cached": 20}, "path": "multi", "prefetch": []}}]}]
    t = sr.turn_calls(recs)
    assert t["by_calls"] == {"0": 1, "1": 1, "2+": 1}
    assert t["by_path"] == {"fast_refuse": 1, "multi": 1, "one_call": 1}
    assert t["prefetch"] == 1 and t["tokens_cached"] == 28
    old = sr.turn_calls([{"transcript": [{"done": {"usage": {"calls": 2}}}]}])
    assert old["by_calls"]["2+"] == 1 and old["prefetch"] is None and old["by_path"] is None


def test_repository_summaries_have_turn_fields():
    for p in SUMMARIES:
        s = json.loads(p.read_text())
        b = s["turns_by_model_calls"]
        assert sum(b.values()) == s["time_s"]["n_turns"], p.name
        assert "tokens_cached" in s["totals"]
