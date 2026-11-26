"""Fill the generated blocks of README.md and docs/ECONOMICS.md from eval/last_run.json and tools/cost_sheet.py.

USAGE
    uv run python tools/update_readme.py --usd-rub 79.5
    uv run python tools/update_readme.py --usd-rub 79.5 --check      # exit 1 if a block is out of date

Blocks (the text between the markers is replaced, the markers stay):
    README.md          <!-- EVAL_TABLE --> ... <!-- /EVAL_TABLE -->
    README.md          <!-- COST_TABLE --> ... <!-- /COST_TABLE -->
    README.md          <!-- LOAD_TABLE --> ... <!-- /LOAD_TABLE -->   (three loads: tokens and ₽ per day, month, year)
    docs/FORM.md       <!-- FORM_COST --> ... <!-- /FORM_COST -->     (section 4 text of the submit form)
After the write it prints the size of the form text (between <!-- FORM --> and <!-- /FORM -->, HTML comments
not counted; the cabinet limit is 10 000 characters with headings).
    docs/ECONOMICS.md  <!-- ECON_TABLES --> ... <!-- /ECON_TABLES -->
Any other flag goes to tools/cost_sheet.py (for example --server-rub-month 1650). The xlsx is not written here;
run tools/cost_sheet.py for it.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cost_sheet as cs  # noqa: E402

ROOT = cs.ROOT


def eval_table_md(run: dict, c: dict) -> str:
    f, t, s = run["facts"], run["time_s"], run.get("pass_by_suite", {})
    suites = ", ".join(f"{k} {v['passed']}/{v['n']}" for k, v in s.items())
    rows = [
        ("Диалогов в прогоне", f"{run['n_dialogs']} ({suites})" if suites else str(run["n_dialogs"])),
        ("Прошли все проверки кодом", f"{run['passed']} из {run['n_dialogs']} ({cs.pct(run['pass_rate'])})"),
        ("Факты в ответах (карточки и суммы): названо / верно / неверно / выдумано",
         f"{f['stated']} / {f['correct']} / {f['wrong']} / {f['invented']}"),
        ("Время полного ответа на реплику, p50 / p90", f"{cs.fmt(t['answer_p50'], 1)} с / {cs.fmt(t['answer_p90'], 1)} с"),
        ("Первый шаг агента виден клиенту, p50",
         f"{cs.fmt(t['first_work_event_p50'], 1)} с" if "first_work_event_p50" in t else "н/д"),
        ("Стоимость модели на диалог, среднее / p90",
         f"{cs.fmt(c['measured_rub'], 2)} ₽ / {cs.fmt(c['cost_p90_rub'], 2)} ₽"),
        ("Закрыто без менеджера", cs.pct(run.get('closed_without_manager_share'))),
        ("Безопасных отказов (проверка не пропустила ответ дважды)", str(run.get("agent_fallbacks", "н/д"))),
    ]
    out = ["| Показатель | Значение |", "|---|---|"] + [f"| {a} | {b} |" for a, b in rows]
    out.append("")
    out.append(f"Прогон {run['date'][:10]}, commit `{run.get('commit')}`, модель `{run['model']}`, режим "
               f"`{run.get('mode', 'auto')}`. Отчёт: `eval/report.md`. Команда: `make eval`, затем `make docs`.")
    return "\n".join(out)


def form_chars(text: str) -> int:
    """Characters of the form text: between <!-- FORM --> and <!-- /FORM -->, HTML comments removed."""
    m = re.search(r"<!-- FORM -->(.*?)<!-- /FORM -->", text, re.S)
    body = m.group(1) if m else text
    body = re.sub(r"<!--.*?-->", "", body, flags=re.S)
    body = re.sub(r"\n{3,}", "\n\n", body)
    return len(body.strip())


def replace_block(text: str, name: str, body: str) -> str:
    pat = re.compile(rf"(<!-- {name} -->)(.*?)(<!-- /{name} -->)", re.S)
    if not pat.search(text):
        raise SystemExit(f"marker <!-- {name} --> not found")
    return pat.sub(lambda m: f"{m.group(1)}\n{body}\n{m.group(3)}", text, count=1)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Fill README and ECONOMICS blocks")
    p.add_argument("--check", action="store_true", help="do not write; exit 1 if a file would change")
    own, rest = p.parse_known_args(argv)
    args = cs.parser().parse_args([*rest, "--no-xlsx"])
    c = cs.build(args)
    run = json.loads(Path(args.run).read_text())
    plan = {
        ROOT / "README.md": {"EVAL_TABLE": eval_table_md(run, c), "COST_TABLE": cs.cost_table_md(c),
                             "LOAD_TABLE": cs.loads_md(c, args)},
        ROOT / "docs" / "ECONOMICS.md": {"ECON_TABLES": cs.economics_md(c, args)},
        ROOT / "docs" / "FORM.md": {"FORM_COST": cs.form_section4(c, args)},
    }
    changed = []
    for path, blocks in plan.items():
        if not path.exists():
            print(f"skip, no file: {path}")
            continue
        old = path.read_text()
        new = old
        for name, body in blocks.items():
            new = replace_block(new, name, body)
        if new != old:
            changed.append(path)
            if not own.check:
                path.write_text(new)
    for path in changed:
        print(("out of date: " if own.check else "updated: ") + str(path.relative_to(ROOT)))
    if not changed:
        print("up to date")
    form = ROOT / "docs" / "FORM.md"
    if form.exists():
        n = form_chars(form.read_text())
        print(f"FORM.md: {n} characters in the form text (limit 10 000, target <= 9 500)")
    return 1 if (own.check and changed) else 0


if __name__ == "__main__":
    sys.exit(main())
