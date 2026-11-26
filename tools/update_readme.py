"""One source of numbers: rewrite every eval-derived block of the documents from ONE eval run.

USAGE
    uv run python tools/update_readme.py --usd-rub 82.313                 # write all blocks
    uv run python tools/update_readme.py --usd-rub 82.313 --check         # exit 1 if a block is out of date
    uv run python tools/update_readme.py --usd-rub 82.313 --run eval/runs/last_run.json
    make docs                                                             # xlsx + this + tools/check_docs.py

The run: eval/last_run.json by default (a run with fewer than 60 dialogs is refused unless --allow-small).
Details of the run (real-request outcomes, КП share, eval USD rate) and the other model contours come from the run
summaries in eval/summaries/ (in git, made by tools/summarize_run.py), so a fresh clone with no eval/runs/ gives the
same blocks (tools/cost_sheet.py).

Blocks (the text between the markers is replaced, the markers stay):
    README.md            EVAL_TABLE, MODEL_TABLE, LOAD_TABLE
    docs/FORM.md         FORM_S1 (opening of section 1), FORM_EVAL (section 2), FORM_MODELS (section 3),
                         FORM_COST (section 4)
    docs/ECONOMICS.md    ECON_TABLES
    docs/PILOT.md        PILOT_DATAMAP
    docs/MODEL_CHOICE.md MODEL_TABLE
After the write the tool fails (exit 1) if a number of the rendered runs (pass ratio, p50, tokens or cost per
dialog) stands in any of these files OUTSIDE a block, and prints the form size per section (limit 10 000 characters
with headings, target 9 500). Any other flag goes to tools/cost_sheet.py.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cost_sheet as cs  # noqa: E402

ROOT = cs.ROOT
FILES = {
    "README.md": ("EVAL_TABLE", "MODEL_TABLE", "LOAD_TABLE"),
    "docs/FORM.md": ("FORM_S1", "FORM_EVAL", "FORM_MODELS", "FORM_COST"),
    "docs/ECONOMICS.md": ("ECON_TABLES",),
    "docs/PILOT.md": ("PILOT_DATAMAP",),
    "docs/MODEL_CHOICE.md": ("MODEL_TABLE",),
}
fmt, pct = cs.fmt, cs.pct


def _suites(run_or_c: dict) -> str:
    s = run_or_c.get("pass_by_suite") or {}
    names = {"customer": "сценарии заказчика", "real": "реальные запросы", "control": "контрольные пробы"}
    return ", ".join(f"{names.get(k, k)} {v['passed']}/{v['n']}" for k, v in s.items())


def eval_table_md(run: dict, c: dict) -> str:
    f, t = run["facts"], run["time_s"]
    r = c.get("real")
    rows = [
        ("Диалогов в прогоне", f"{run['n_dialogs']} ({_suites(run)})"),
        ("Прошли все проверки кодом", f"{run['passed']} из {run['n_dialogs']} ({pct(run['pass_rate'])})"),
        ("Факты в ответах (карточки и суммы): названо / верно / неверно / выдумано",
         f"{f['stated']} / {f['correct']} / {f['wrong']} / {f['invented']}"),
        ("Полный ответ на реплику, p50 / p90", f"{fmt(t['answer_p50'], 1)} с / {fmt(t['answer_p90'], 1)} с"),
        ("Первый шаг агента виден клиенту, p50",
         f"{fmt(t['first_work_event_p50'], 1)} с" if "first_work_event_p50" in t else "н/д"),
        ("Модель на диалог, среднее / p90", f"{fmt(c['measured_rub'], 2)} ₽ / {fmt(c['cost_p90_rub'], 2)} ₽"),
        ("Закрыто без менеджера, только реальные запросы (карточка или база знаний; вопрос не считается)",
         f"{r['closed']} из {r['n']} = {pct(r['closed_share'], 0)}, 95 % интервал "
         f"{cs.pct_range(r['ci_low'], r['ci_high'])}" if r else "н/д"),
        ("Реальные запросы: вопрос / передача по правилу заказчика / передача по другой причине",
         f"{r['counts']['question']} / {r['counts']['handoff_rule']} / {r['counts']['handoff_other']}" if r else "н/д"),
        ("Безопасных отказов (проверка не пропустила ответ дважды)", str(run.get("agent_fallbacks", "н/д"))),
    ]
    out = ["| Показатель | Значение |", "|---|---|"] + [f"| {a} | {b} |" for a, b in rows]
    out.append("")
    out.append(f"Прогон {run['date'][:10]}, commit `{run.get('commit')}`, модель `{run['model']}`, режим "
               f"`{run.get('mode', 'auto')}`. Отчёт: `{c.get('report', 'eval/report.md')}`. Команда: `make eval`, "
               f"затем `make docs`.")
    return "\n".join(out)


def form_s1(run: dict, c: dict) -> str:
    t, f = run["time_s"], run["facts"]
    return (f"«Подбор» отвечает в чате Store.softline.ru за {fmt(t['answer_p50'], 0)} с (p50) вместо 2 минут: "
            f"подбирает лицензию по фиду магазина (136 040 позиций), отвечает по базам знаний, сложное передаёт "
            f"менеджеру. На {run['n_dialogs']} диалогах eval: {f['invented']} выдуманных и {f['wrong']} неверных "
            f"цен и товаров из {f['stated']} названных.")


def form_eval(run: dict, c: dict) -> str:
    t, f = run["time_s"], run["facts"]
    r = c.get("real")
    closed = (f"{pct(r['closed_share'], 0)} реальных запросов (интервал {cs.pct_range(r['ci_low'], r['ci_high'])}; "
              f"вопрос клиенту не считается)") if r else pct(c["closed_share"], 0)
    return (f"Eval: {run['n_dialogs']} диалогов ({_suites(run)}), клиента играет модель, проверяет код. Прошли все "
            f"проверки {run['passed']} из {run['n_dialogs']}; фактов в ответах {f['stated']}, неверных {f['wrong']}, "
            f"выдуманных {f['invented']}; без менеджера закрыто {closed}; ответ p50 {fmt(t['answer_p50'], 1)} с, "
            f"p90 {fmt(t['answer_p90'], 1)} с. Прогон {run['date'][:10]}, commit {run.get('commit')}.")


def form_models(run: dict, c: dict) -> str:
    alts = {a["key"]: a for a in c.get("alts") or []}
    g, o = alts.get("gigachat"), alts.get("own")
    parts = [f"Модель по умолчанию {run['model']} через OpenRouter (демо, облако за рубежом): {run['passed']}/"
             f"{run['n_dialogs']} на eval."]
    if g or o:
        x = []
        if g:
            x.append(f"GigaChat-2-Max, облако в РФ ({g['passed']}/{g['n']}, {g['facts'].get('wrong', 0)} неверных "
                     f"фактов)")
        if o:
            x.append(f"своя Qwen3.8-27B на одной RTX 3090 через llama.cpp ({o['passed']}/{o['n']}, ответ p50 "
                     f"{fmt(o['p50'], 0)} с, данные не покидают контур)")
        parts.append("Для данных в РФ на том же eval проверены " + " и ".join(x) + ".")
    return " ".join(parts)


def names_masked() -> bool:
    """True when app/agent/pii.py masks person or company names (another change adds it; read the code)."""
    p = ROOT / "app" / "agent" / "pii.py"
    code = p.read_text() if p.exists() else ""
    return bool(re.search(r"ФИО|\[имя\]|\[компания\]|NAME_RE|COMPANY_RE|ORG_RE|PERSON_RE", code))


def pilot_datamap(run: dict, c: dict) -> str:
    alts = {a["key"]: a for a in c.get("alts") or []}
    g, o = alts.get("gigachat"), alts.get("own")
    t = run["time_s"]
    rows = [("Облачная модель по умолчанию (OpenRouter, за рубежом)",
             "текст реплики после маскирования, результаты инструментов (каталог, база знаний)",
             "телефон, e-mail, ИНН, КПП, ОГРН, длинные номера" + (", ФИО, названия компаний с правовой формой" if names_masked() else ""),
             ("адрес; имя без известного имени или окончания фамилии (правила консервативные)" if names_masked() else
              "ФИО, название компании, адрес в свободном тексте <!-- CHECK: маскирование ФИО и компаний в "
              "app/agent/pii.py в работе у другого агента; перепроверить после его коммита -->"),
             f"{run['passed']}/{run['n_dialogs']}, ответ p50 {fmt(t['answer_p50'], 1)} с")]
    if g:
        rows.append(("GigaChat-2-Max (облако Сбера в РФ)", "за пределы РФ ничего; текст уходит в облако в РФ",
                     "то же", "то же, но данные остаются в РФ",
                     f"{g['passed']}/{g['n']}, {g['facts'].get('wrong', 0)} неверных фактов, ответ p50 "
                     f"{fmt(g['p50'], 1)} с"))
    if o:
        rows.append(("Своя Qwen3.8-27B на ВМ заказчика (llama.cpp, 1 × RTX 3090)", "ничего",
                     "то же", "не важно: данные не покидают контур",
                     f"{o['passed']}/{o['n']}, ответ p50 {fmt(o['p50'], 0)} с; 1 диалог за раз, 2 максимум"))
    out = ["| Контур модели | Что уходит из контура | Что маскируется | Что не маскируется | Качество на eval |",
           "|---|---|---|---|---|"]
    out += [f"| {a} | {b} | {d} | {e} | {q} |" for a, b, d, e, q in rows]
    return "\n".join(out)


def form_chars(text: str) -> int:
    """Characters of the form text: between <!-- FORM --> and <!-- /FORM -->, HTML comments removed."""
    m = re.search(r"<!-- FORM -->(.*?)<!-- /FORM -->", text, re.S)
    body = m.group(1) if m else text
    body = re.sub(r"<!--.*?-->", "", body, flags=re.S)
    body = re.sub(r"[ \t]+\n", "\n", body)
    body = re.sub(r"\n{3,}", "\n\n", body)
    return len(body.strip())


def form_sections(text: str) -> list[tuple[str, int]]:
    m = re.search(r"<!-- FORM -->(.*?)<!-- /FORM -->", text, re.S)
    body = m.group(1) if m else text
    parts = re.split(r"(?m)^(?=## )", body)
    return [(p.splitlines()[0].strip(), form_chars(p)) for p in parts if p.strip().startswith("## ")]


def replace_block(text: str, name: str, body: str) -> str:
    pat = re.compile(rf"(<!-- {name} -->)(.*?)(<!-- /{name} -->)", re.S)
    if not pat.search(text):
        raise SystemExit(f"marker <!-- {name} --> not found")
    return pat.sub(lambda m: f"{m.group(1)}\n{body}\n{m.group(3)}", text, count=1)


def outside_blocks(text: str) -> list[tuple[int, str]]:
    """Lines of the text that are not inside a generated block (line number, line)."""
    out, inside = [], None
    for i, line in enumerate(text.splitlines(), 1):
        m_open = re.search(r"<!-- ([A-Z0-9_]+) -->", line)
        if inside is None and m_open and m_open.group(1) in BLOCKS:
            inside = m_open.group(1)
            continue
        if inside and f"<!-- /{inside} -->" in line:
            inside = None
            continue
        if inside is None:
            out.append((i, line))
    return out


BLOCKS = {b for bs in FILES.values() for b in bs}


def eval_tokens(run: dict, c: dict) -> list[str]:
    """Strings that only an eval run produces: pass ratios, p50 / p90, tokens and cost per dialog."""
    toks: list[str] = []
    rows = [(run["passed"], run["n_dialogs"], run["time_s"].get("answer_p50"), run["time_s"].get("answer_p90"),
             c["tokens_in_per_dialog"], c["measured_rub"])]
    for a in c.get("alts") or []:
        rows.append((a["passed"], a["n"], a["p50"], a["p90"], a["tokens_in"],
                     a["rub"][c["loads"][-1]] if a["cost"] == "tokens" else None))
    for passed, n, p50, p90, tin, rub_d in rows:
        toks += [f"{passed}/{n}", f"{passed} / {n}", f"{passed} из {n}", f"{passed} of {n}"]
        for v in (p50, p90):
            if v:
                toks += [f"{fmt(v, 1)} с", f"{v:.1f} s"]
        if tin:
            toks += [fmt(tin, 0), f"{tin:,.0f}"]
        if rub_d and rub_d > 0.01:
            toks += [f"{fmt(rub_d, 2)} ₽"]
    return sorted({t for t in toks if len(t) >= 4})


def stray_numbers(path: Path, text: str, toks: list[str]) -> list[str]:
    hits = []
    for i, line in outside_blocks(text):
        clean = re.sub(r"<!--.*?-->", "", line)
        for t in toks:
            if re.search(rf"(?<![\d,.]){re.escape(t)}(?![\d,])", clean):
                hits.append(f"{path.relative_to(ROOT)}:{i}: eval number «{t}» outside a generated block")
    return hits


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Rewrite the eval-derived blocks of the documents")
    p.add_argument("--check", action="store_true", help="do not write; exit 1 if a file would change")
    own, rest = p.parse_known_args(argv)
    args = cs.parser().parse_args([*rest, "--no-xlsx"])
    c = cs.build(args)
    run = cs.runs.load_run(args.run, allow_small=args.allow_small)
    gen = {"EVAL_TABLE": eval_table_md(run, c), "MODEL_TABLE": cs.models_md(c), "LOAD_TABLE": cs.loads_md(c, args),
           "FORM_S1": form_s1(run, c), "FORM_EVAL": form_eval(run, c), "FORM_MODELS": form_models(run, c),
           "FORM_COST": cs.form_section4(c, args), "ECON_TABLES": cs.economics_md(c, args),
           "PILOT_DATAMAP": pilot_datamap(run, c)}
    changed, problems = [], []
    toks = eval_tokens(run, c)
    for rel, blocks in FILES.items():
        path = ROOT / rel
        if not path.exists():
            problems.append(f"{rel}: file missing")
            continue
        old = path.read_text()
        new = old
        for name in blocks:
            new = replace_block(new, name, gen[name])
        if new != old:
            changed.append(rel)
            if not own.check:
                path.write_text(new)
        problems += stray_numbers(path, new, toks)
    for rel in changed:
        print(("out of date: " if own.check else "updated: ") + rel)
    if not changed:
        print("up to date")
    print(f"run: {c.get('run_path')} ({c['n_dialogs']} dialogs, commit {c['commit']})")
    form = ROOT / "docs" / "FORM.md"
    if form.exists():
        txt = form.read_text()
        for head, n in form_sections(txt):
            print(f"  {n:5d}  {head}")
        n = form_chars(txt)
        print(f"FORM.md: {n} characters in the form text (limit 10 000, target <= 9 500)"
              + ("" if n <= 9500 else "  OVER TARGET"))
        if n > 9500:
            problems.append(f"docs/FORM.md: {n} characters, over the 9 500 target")
    for x in problems:
        print("FAIL " + x)
    return 1 if (problems or (own.check and changed)) else 0


if __name__ == "__main__":
    sys.exit(main())
