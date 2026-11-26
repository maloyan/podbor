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
    README.md            EVAL_TABLE, MODEL_TABLE, LOAD_TABLE, TOOLS_TABLE (from app/agent/tools.py), CALLS_TABLE
    docs/FORM.md         FORM_S1 (opening of section 1), FORM_TOOLS (agent loop + tool list, section 2),
                         FORM_EVAL (section 2), FORM_MODELS (section 3), FORM_COST (section 4)
    eval/report*.md      REPORT_REAL: the share «closed with no manager» by the definition of the docs (if the
                         marker is missing, e.g. after a rerun of eval/run.py, the block is put after the line
                         «- Closed with no manager:»)
The tool list comes from the registry TOOL_SCHEMAS of app/agent/tools.py, the loop limits from the defaults of
AGENT_MAX_STEPS and TURN_MAX_CALLS in app/agent/loop.py. A tool with no Russian description in TOOL_RU (or an entry
of TOOL_RU that is not a tool) fails the tool, so the documents cannot drift from the code.
    docs/ECONOMICS.md    ECON_TABLES
    docs/PILOT.md        PILOT_DATAMAP, PILOT_CAPACITY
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
    "README.md": ("EVAL_TABLE", "MODEL_TABLE", "LOAD_TABLE", "TOOLS_TABLE", "CALLS_TABLE"),
    "docs/FORM.md": ("FORM_S1", "FORM_TOOLS", "FORM_EVAL", "FORM_MODELS", "FORM_COST"),
    "docs/ECONOMICS.md": ("ECON_TABLES",),
    "docs/PILOT.md": ("PILOT_DATAMAP", "PILOT_CAPACITY"),
    "docs/MODEL_CHOICE.md": ("MODEL_TABLE",),
}
fmt, pct = cs.fmt, cs.pct
# eval reports: block REPORT_REAL, built from the summary of the same run (main run, then cs.ALT_RUNS keys)
REPORTS = {"eval/report.md": "default", "eval/report_gigachat.md": "gigachat", "eval/report_selfhosted.md": "own"}

# Russian text for each tool of app/agent/tools.py TOOL_SCHEMAS: (README table, short form of docs/FORM.md).
TOOL_RU = {
    "catalog_search": ("линейки по названию, вендору, категории, с транслитом и опечатками", "поиск линеек в каталоге"),
    "lookup_list": ("список позиций клиента: артикулы, id, ссылки на магазин, названия",
                    "проверка списка позиций (артикулы, ссылки, названия)"),
    "line_variants": ("какие редакции, лицензии, сроки и диапазоны есть; что ещё спросить",
                      "варианты линейки (редакции, лицензии, сроки, диапазоны, что ещё спросить)"),
    "pick_offer": ("точное предложение и сумма на количество; `no_match` с ближайшими значениями",
                   "выбор точного предложения и суммы"),
    "price_offer": ("цена одного предложения на новое количество", "цена на новое количество"),
    "need_variants": ("2 варианта под потребность клиента, уже с ценой", "2 варианта под потребность"),
    "find_analogs": ("аналоги в той же категории с признаком российского ПО и источником",
                     "аналоги с признаком российского ПО"),
    "kb_search": ("база знаний магазина: заказ, оплата, доставка ключей, документы, НДС", "база знаний"),
    "kp_draft": ("черновик КП в PDF, только после согласия клиента", "черновик КП"),
    "product_page": ("страница товара на Store: срок доставки, правила лицензирования, системные требования, кто может "
                     "купить; цитата с источником, цены никогда не берёт", "страница товара (доставка, правила лицензирования)"),
    "handoff": ("передача менеджеру с кодом причины и сводкой", "передача менеджеру"),
}


def tool_names() -> list[str]:
    sys.path.insert(0, str(ROOT))
    from app.agent.tools import TOOL_NAMES  # noqa: PLC0415
    missing = [n for n in TOOL_NAMES if n not in TOOL_RU]
    extra = [n for n in TOOL_RU if n not in TOOL_NAMES]
    if missing or extra:
        raise SystemExit(f"TOOL_RU in tools/update_readme.py differs from app/agent/tools.py: no text for {missing}, "
                         f"no tool for {extra}")
    return list(TOOL_NAMES)


def loop_limits() -> dict[str, int]:
    """Defaults of AGENT_MAX_STEPS and TURN_MAX_CALLS in app/agent/loop.py."""
    code = (ROOT / "app" / "agent" / "loop.py").read_text()
    out = {}
    for name in ("AGENT_MAX_STEPS", "TURN_MAX_CALLS"):
        m = re.search(rf'os\.getenv\("{name}", "(\d+)"\)', code)
        if not m:
            raise SystemExit(f"app/agent/loop.py: no default for {name}")
        out[name] = int(m.group(1))
    return out


def tools_table_md() -> str:
    names = tool_names()
    out = [f"Инструментов {len(names)}; список строится из реестра `TOOL_SCHEMAS` в `app/agent/tools.py`.", "",
           "| Инструмент | Что делает |", "|---|---|"]
    out += [f"| `{n}` | {TOOL_RU[n][0]} |" for n in names]
    return "\n".join(out)


def form_tools(run: dict | None = None) -> str:
    names, lim = tool_names(), loop_limits()
    code_txt = ""
    if run is not None:
        sp = cs.summary_path(run)
        s = cs.load_summary(sp) if sp and sp.exists() else {}
        b, pre = s.get("turns_by_model_calls"), s.get("turns_with_prefetch")
        if b:
            n = sum(b.values())
            code_txt = (f" Код сам отвечает без модели на {pct(b['0'] / n, 0)} реплик (правило: вне темы, кнопка "
                        f"оператора, точное совпадение) и в {pct((pre or 0) / n, 0)} реплик ищет в каталоге или базе "
                        f"знаний до первого вызова модели (eval, {run['model'].split('/')[-1]}).")
    return (f"Дальше цикл агента: до {lim['TURN_MAX_CALLS']} вызовов модели на реплику (`TURN_MAX_CALLS`); в одном "
            f"вызове модель может запросить несколько инструментов и следующий шаг выбирает по их результатам. "
            f"Финальный ответ модели = JSON: текст, id карточек, быстрые ответы, id источников, флаг передачи, "
            f"уверенность.{code_txt}\n\nИнструменты ({len(names)}): " + "; ".join(TOOL_RU[n][1] for n in names) + ".")


def _load_summaries(run: dict) -> list[tuple[str, dict]]:
    out = []
    sp = cs.summary_path(run)
    if sp and sp.exists():
        out.append(("default", run["model"].split("/")[-1] + ", облако за рубежом", cs.load_summary(sp)))
    for a in cs.ALT_RUNS:
        p = ROOT / a["summary"]
        if p.exists():
            out.append((a["key"], a["label"], cs.load_summary(p)))
    return out


def calls_table_md(run: dict, c: dict) -> str:
    """Share of client turns answered with 0 / 1 / 2+ model calls, per contour, from the run summaries."""
    out = ["| Модель (прогон) | Реплик | 0 вызовов: ответ кодом | 1 вызов | 2 и больше | Код искал до модели | "
           "Вызовов на реплику |", "|---|---|---|---|---|---|---|"]
    main = None
    for key, label, s in _load_summaries(run):
        b = s.get("turns_by_model_calls")
        if not b:
            continue
        n = sum(b.values())
        main = main or (s, n)
        out.append(f"| {label} (`{s.get('commit')}`) | {n} | {b['0']} = {pct(b['0'] / n, 0)} | {b['1']} = "
                   f"{pct(b['1'] / n, 0)} | {b['2+']} = {pct(b['2+'] / n, 0)} | "
                   + (f"{s['turns_with_prefetch']} = {pct(s['turns_with_prefetch'] / n, 0)}"
                      if s.get("turns_with_prefetch") is not None else "н/д") + " | "
                   + f"{fmt(s.get('llm_calls_per_turn') or 0, 2)} |")
    if not main:
        return "Сводки прогонов без разбивки по репликам: пересоберите их `make summaries`."
    s, n = main
    fast = sum(v for k, v in (s.get("turns_by_path") or {}).items() if k.startswith("fast_") or k == "no_model")
    out.append("")
    out.append(f"Реплика = одно сообщение клиента. «Ответ кодом» = правило без модели: отказ вне темы, кнопка "
               f"оператора, точное совпадение в базе знаний или в каталоге, тендер, позиция без цены "
               f"({fast} из {n} реплик модели по умолчанию). «Код искал до модели» = сервер сам вызвал поиск по "
               f"каталогу или базе знаний и отдал результат модели в первом же вызове. Источник: поля "
               f"`turns_by_model_calls`, `turns_by_path`, `turns_with_prefetch` в `eval/summaries/*.json`. «н/д»: прогон шёл на commit, который ещё не писал путь "
               f"ответа и поиск до модели в лог, поэтому для них виден только счёт вызовов модели.")
    return "\n".join(out)


def report_real(c: dict, key: str) -> str | None:
    if key == "default":
        r, n_all, share_all = c.get("real"), c["n_dialogs"], c.get("closed_all")
    else:
        a = next((x for x in c.get("alts") or [] if x["key"] == key), None)
        if not a:
            return None
        s = cs.load_summary(ROOT / a["summary"])
        r, n_all, share_all = a.get("real"), a["n"], s.get("closed_without_manager_share")
    if not r:
        return None
    return (f"- Closed with no manager, the definition of the docs (README, docs/ECONOMICS.md): real client requests "
            f"only, an offer card or a knowledge-base answer; a question or a hand-off is not closed: {r['closed']} "
            f"of {r['n']} = {r['closed_share'] * 100:.1f} % (95 % Wilson {r['ci_low'] * 100:.0f}-"
            f"{r['ci_high'] * 100:.0f} %). The line above ({(share_all or 0) * 100:.1f} %) is the eval/run.py "
            f"share: all {n_all} dialogs, control probes included, any answer with no hand-off (a question too). "
            f"Both come from the same run; the docs use the first one.")


def put_report_block(text: str, body: str) -> str:
    if "<!-- REPORT_REAL -->" in text:
        return replace_block(text, "REPORT_REAL", body)
    m = re.search(r"(?m)^- Closed with no manager: .*$", text)
    if not m:
        raise SystemExit("report: no line «- Closed with no manager:»")
    return text[:m.end()] + f"\n<!-- REPORT_REAL -->\n{body}\n<!-- /REPORT_REAL -->" + text[m.end():]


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
    return (f"«Подбор» отвечает в чате Store.softline.ru за {fmt(t['answer_p50'], 0)} с (p50, модель "
            f"{run['model'].split('/')[-1]}) вместо 2 минут: "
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
    t = run["time_s"]
    parts = [f"Модель по умолчанию {run['model']} через OpenRouter (демо, облако за рубежом): {run['passed']}/"
             f"{run['n_dialogs']}, ответ p50 {fmt(t['answer_p50'], 0)} с, commit {str(run.get('commit'))[:7]}."]
    if g or o:
        x = []
        if g:
            x.append(f"GigaChat-2-Max, облако в РФ ({g['passed']}/{g['n']}, {g['facts'].get('wrong', 0)} неверных "
                     f"фактов, p50 {fmt(g['p50'], 0)} с, commit {str(g.get('commit'))[:7]})")
        if o:
            x.append(f"своя Qwen3.8-27B на одной RTX 3090 через llama.cpp ({o['passed']}/{o['n']}, p50 "
                     f"{fmt(o['p50'], 0)} с, commit {str(o.get('commit'))[:7]}, данные не покидают контур)")
        parts.append("Для данных в РФ измерены " + " и ".join(x) + ". Это отдельные прогоны на разных commit; в "
                     "прогоне GigaChat нет 3 проб о странице товара." if g and g["n"] != run["n_dialogs"] else
                     "Для данных в РФ измерены " + " и ".join(x) + ". Это отдельные прогоны на разных commit.")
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


def loop_claims(path: Path, text: str) -> list[str]:
    """Sentences outside the blocks that state the loop limit or the tool count must match the code."""
    lim, n_tools = loop_limits(), len(tool_names())
    hits = []
    for i, line in outside_blocks(text):
        for m in re.finditer(r"до (\d+) (?:вызовов модели|шагов) на реплику", line):
            if int(m.group(1)) != lim["TURN_MAX_CALLS"]:
                hits.append(f"{path.relative_to(ROOT)}:{i}: «{m.group(0)}», code TURN_MAX_CALLS = {lim['TURN_MAX_CALLS']}")
        for m in re.finditer(r"Инструмент(?:ы|ов) \((\d+)\)|(\d+) инструмент", line):
            k = int(m.group(1) or m.group(2))
            if k != n_tools:
                hits.append(f"{path.relative_to(ROOT)}:{i}: «{m.group(0)}», app/agent/tools.py has {n_tools} tools")
    return hits


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Rewrite the eval-derived blocks of the documents")
    p.add_argument("--check", action="store_true", help="do not write; exit 1 if a file would change")
    own, rest = p.parse_known_args(argv)
    args = cs.parser().parse_args([*rest, "--no-xlsx"])
    c = cs.build(args)
    run = cs.runs.load_run(args.run, allow_small=args.allow_small)
    gen = {"EVAL_TABLE": eval_table_md(run, c), "MODEL_TABLE": cs.models_md(c), "LOAD_TABLE": cs.loads_md(c, args),
           "TOOLS_TABLE": tools_table_md(), "CALLS_TABLE": calls_table_md(run, c), "FORM_TOOLS": form_tools(run),
           "FORM_S1": form_s1(run, c), "FORM_EVAL": form_eval(run, c), "FORM_MODELS": form_models(run, c),
           "FORM_COST": cs.form_section4(c, args), "ECON_TABLES": cs.economics_md(c, args),
           "PILOT_DATAMAP": pilot_datamap(run, c), "PILOT_CAPACITY": cs.capacity_md(c)}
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
        problems += loop_claims(path, new)
    for rel, key in REPORTS.items():
        path = ROOT / rel
        body = report_real(c, key)
        if not path.exists() or body is None:
            continue
        old = path.read_text()
        new = put_report_block(old, body)
        if new != old:
            changed.append(rel)
            if not own.check:
                path.write_text(new)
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
