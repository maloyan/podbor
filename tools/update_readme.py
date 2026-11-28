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
    README.md            HEADLINE (one sentence: SOURCE_RUN + SUITE_JURY12 run + attacks), EVAL_TABLE, MODEL_TABLE, LOAD_TABLE, TOOLS_TABLE (from app/agent/tools.py), CALLS_TABLE,
                         SUITES_TABLE («Наборы проверок»: SOURCE_RUN + the SUITE_* runs of tools/Makefile.inc +
                         eval/attacks_summary.json + eval/replay_summary.json), SPEED_TABLE (eval, replay, stand
                         probes of docs/data/), REPLAY_SHORT (eval/replay_summary.json), FEED_REFRESH (docs/data/)
    docs/FORM.md         FORM_S1 (opening of section 1), FORM_TOOLS (agent loop + tool list, section 2),
                         FORM_EVAL (section 2), FORM_MODELS (section 3), FORM_COST (section 4)
    eval/report*.md      REPORT_REAL: the share «closed with no manager» by the definition of the docs (if the
                         marker is missing, e.g. after a rerun of eval/run.py, the block is put after the line
                         «- Closed with no manager:»)
The tool list comes from the registry TOOL_SCHEMAS of app/agent/tools.py, the loop limits from the defaults of
AGENT_MAX_STEPS and TURN_MAX_CALLS in app/agent/loop.py. A tool with no Russian description in TOOL_RU (or an entry
of TOOL_RU that is not a tool) fails the tool, so the documents cannot drift from the code.
    docs/ECONOMICS.md    ECON_TABLES, ECON_TURNS (cost by turns, tokens per day), ECON_REPLAY
    docs/PILOT.md        PILOT_DATAMAP, PILOT_CAPACITY, PILOT_REPLAY
    docs/MODEL_CHOICE.md OPEN_TABLE (open-weights runs of 27.11, eval/summaries/open_*), CLOSED_REF (closed models,
                         reference only), MODEL_BENCH, MODEL_TABLE, GIGA_RU; README.md has OPEN_TABLE too
    docs/JURY_GUIDE.md   JURY_SPEED (same table as SPEED_TABLE)
    docs/DEPLOY.md       DEPLOY_FEED (same text as FEED_REFRESH)
The replay numbers (eval/replay_summary.json) feed REPLAY_SHORT, ECON_REPLAY, PILOT_REPLAY, FORM_S1, the speed table
and the suites table; docs/REPLAY.md itself is written by tools/replay_doc.py from the same file (make replay-doc).
After the write the tool fails (exit 1) if a number of the rendered runs (pass ratio, p50, tokens or cost per
dialog) stands in any of these files OUTSIDE a block, and prints the form size per section (limit 10 000 characters
with headings, target 9 500). Any other flag goes to tools/cost_sheet.py.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cost_sheet as cs  # noqa: E402
import replay_doc as rd  # noqa: E402

ROOT = cs.ROOT
FILES = {
    "README.md": ("HEADLINE", "EVAL_TABLE", "SUITES_TABLE", "SPEED_TABLE", "REPLAY_SHORT", "GIGA_RU", "BENCH_SHORT", "MODEL_TABLE",
                  "LOAD_TABLE", "TOOLS_TABLE", "CALLS_TABLE", "FEED_REFRESH", "CLOSED_TABLE", "OPEN_TABLE"),
    "docs/FORM.md": ("FORM_S1", "FORM_OPEN", "FORM_TOOLS", "FORM_EVAL", "FORM_MODELS", "FORM_COST"),
    "docs/ECONOMICS.md": ("ECON_TABLES", "ECON_TURNS", "ECON_REPLAY"),
    "docs/PILOT.md": ("PILOT_DATAMAP", "PILOT_CAPACITY", "PILOT_REPLAY"),
    "docs/JURY_GUIDE.md": ("JURY_SPEED",),
    "docs/DEPLOY.md": ("DEPLOY_FEED",),
    "docs/GUARDS.md": ("GUARDS_ATTACKS",),
    "docs/MODEL_CHOICE.md": ("OPEN_TABLE", "CLOSED_REF", "MODEL_BENCH", "MODEL_TABLE", "GIGA_RU"),
}
fmt, pct = cs.fmt, cs.pct
# eval reports: block REPORT_REAL, built from the summary of the same run (main run, then cs.ALT_RUNS keys)
# (eval/report_gigachat.md keeps its own block: the GigaChat row now comes from the wave 7 run, not from that report)
# eval/report.md is the report of an older Haiku run (a712f8f); since the source run moved to the open-weights runs of
# 27.11 its block is no longer rewritten (the summary of the source run has no such report file).
REPORTS = {"eval/report_selfhosted.md": "own"}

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
            f"уверенность.{code_txt}\n\nИнструменты ({len(names)}): " + ", ".join(f"`{n}`" for n in names)
            + " (что делает каждый: таблица в README).")


def _load_summaries(run: dict) -> list[tuple[str, dict]]:
    out = []
    sp = cs.summary_path(run)
    if sp and sp.exists():
        out.append(("default", run["model"].split("/")[-1] + ", облачный API (модель стенда)", cs.load_summary(sp)))
    for a in cs.ALT_RUNS:
        p = ROOT / a["summary"]
        if p.exists():
            label = a["label"] + (" (закрытые веса, для сравнения)" if a.get("ref") else ", своя GPU")
            out.append((a["key"], label, cs.load_summary(p)))
    return out


def who_plays(s: dict) -> str:
    """Who wrote the client turns of a run: rules only, or a model and rules."""
    return ("клиента играют модель и правила" if (s.get("simulated_client") or {}).get("kind") == "model and rules"
            else "клиента играют правила")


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
    fast = (s.get("turns_by_model_calls") or {}).get("0", 0)
    out.append("")
    out.append(f"Реплика = одно сообщение клиента. «Ответ кодом» = правило без модели: отказ вне темы, кнопка "
               f"оператора, точное совпадение в базе знаний или в каталоге, тендер, позиция без цены, аналог, "
               f"спецификация строка в строку "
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
        (f"Модель на диалог eval (в среднем {fmt(c['turns_per_dialog'], 2)} реплики), среднее / p90; на одну реплику",
         f"{fmt(c['measured_rub'], 2)} ₽ / {fmt(c['cost_p90_rub'], 2)} ₽; {fmt(c['measured_rub'] / c['turns_per_dialog'], 2)} ₽"),
        ("Закрыто без менеджера, только реальные запросы (карточка или база знаний; вопрос не считается)",
         f"{r['closed']} из {r['n']} = {pct(r['closed_share'], 0)}, 95 % интервал "
         f"{cs.pct_range(r['ci_low'], r['ci_high'])}" if r else "н/д"),
        ("Реальные запросы: вопрос / передача по правилу заказчика / передача по другой причине",
         f"{r['counts']['question']} / {r['counts']['handoff_rule']} / {r['counts']['handoff_other']}" if r else "н/д"),
        ("Безопасных отказов (проверка не пропустила ответ дважды) / передач с кодом `checker_fallback` / "
         "реплик, где модель не ответила и ответил код (`turns_degraded`)",
         f"{run.get('agent_fallbacks', 'н/д')} / {(run.get('handoffs_by_code') or {}).get('checker_fallback', 0)} / "
         f"{run.get('turns_degraded', 'н/д')}"),
    ]
    out = ["| Показатель | Значение |", "|---|---|"] + [f"| {a} | {b} |" for a, b in rows]
    out.append("")
    out.append(f"Прогон {run['date'][:10]}, commit `{run.get('commit')}`, модель `{run['model']}`, режим "
               f"`{run.get('mode', 'auto')}`. Отчёт: `eval/runs/report_{re.sub(r'_20\d\d-\d\d-\d\d$', '', Path(run['_path']).stem)}"
               f".md` (не в git, сводка прогона: `eval/summaries/{Path(run['_path']).name}`). Команда: `make eval`, "
               f"затем `make docs`.")
    return "\n".join(out)


def jury_mix() -> dict | None:
    """The run of the suite jury12 (SUITE_JURY12 of tools/Makefile.inc): jury12 + spec + customer in one run."""
    p = ROOT / "eval" / "summaries" / f"{suite_runs().get('jury12') or ''}.json"
    return cs.load_summary(p) if p.exists() else None


def headline(run: dict) -> str:
    """One sentence with the main numbers: the source run (suite all), the jury mix run, the attacks. The commit and
    the date are named once only when all three runs share them; else each part names its own."""
    a, m = load_json(ATTACKS_SUMMARY), jury_mix()
    rc = str(run.get("commit") or "?")[:7]
    same = (m is not None and str(m.get("commit") or "")[:7] == rc
            and (a is None or str(a.get("commit") or "")[:7] == rc))
    f = dict(run["facts"])
    parts = [f"{run['passed']} из {run['n_dialogs']} диалогов основного набора"
             + ("" if same else f" (commit {rc})")]
    if m:
        for k in ("stated", "wrong", "invented"):
            f[k] = f.get(k, 0) + (m.get("facts") or {}).get(k, 0)
        parts.append(f"{m['passed']} из {m['n_dialogs']} набора трудных случаев (наша проверка: "
                     + " + ".join(sorted(m.get("pass_by_suite") or {}, key=lambda s: ({"jury12": 0, "spec": 1, "customer": 2}.get(s, 3), s)))
                     + (")" if same else f", commit {str(m.get('commit'))[:7]})"))
    out = (" и ".join(parts) + f", {f['wrong']} неверных и {f['invented']} выдуманных цен, сумм и артикулов из "
           f"{f['stated']} названных")
    if a:
        out += f"; атаки {a['blocked']} из {a['n']}" + ("" if same else f" (commit {str(a.get('commit'))[:7]})")
    return out + (f" (модель стенда `{run['model']}`, commit {rc}, прогоны {run['date'][:10]})" if same else "")


def readme_headline(run: dict) -> str:
    return (f"**Проверено кодом, не моделью:** {headline(run)}. Подробно: таблица «Наборы проверок» ниже. Наборы "
            f"`jury`, `jury10`, `jury11`, `replay` и разбор 495 обращений на этом коде не перепрогонялись: их строки "
            f"несут свои commit и дату.")


def form_s1(run: dict, c: dict) -> str:
    """Opening of section 1: the checkable numbers, each from its own file."""
    rp = load_json(REPLAY_SUMMARY)
    m = jury_mix()
    out = f"Проверено кодом, не моделью: {headline(run)}."
    cust = (run.get("pass_by_suite") or {}).get("customer")
    mix = ((m or {}).get("pass_by_suite") or {}).get("customer")
    if cust:
        bad = [x["case_id"] for x in run.get("failed") or [] if x.get("suite") == "customer"]
        if not bad and mix and mix["passed"] == mix["n"]:
            out += f" Сценарии заказчика {cust['passed']} из {cust['n']} в обоих прогонах."
        else:
            out += (f" Сценарии заказчика: {cust['passed']} из {cust['n']} в основном наборе"
                    + (f" (не прошёл `{'`, `'.join(bad)}`)" if bad else "")
                    + (f", {mix['passed']} из {mix['n']} в наборе трудных случаев" if mix else "") + ".")
    if rp:
        ts = rp.get("true_success") or {}
        bc = ts.get("by_class") or {}
        wrong = (ts.get("judged") or 0) - (ts.get("right") or 0)
        q = rp["outcomes"].get("question", 0)
        out += (f" {rp['n']} обращений задачи (commit {rp['run'].get('commit')}, не перепрогонялись): без передачи "
                f"менеджеру {rd.pct(rp['answered_without_manager'], rp['n'])} ({rp['answered_without_manager']} из "
                f"{rp['n']}, из них {q} уточняющий вопрос), закрыто первым ответом "
                f"{rd.pct(rp['closed_first_turn'], rp['n'])}; цен и артикулов карточек {rp['facts']['stated']}, "
                f"неверных {rp['facts']['wrong']}.")
        if ts.get("judged"):
            # wrong outcomes where the rule expected an answer (offer, kb, offer or question) and the agent asked
            # a question or handed off: a too careful outcome, not a wrong product
            wr = ts.get("wrong") or {}
            ans = ("offer", "kb", "offer_or_question")
            q_in = sum(len(v) for k, v in wr.items() if k.split("->")[0] in ans and k.endswith("->question"))
            h_in = sum(len(v) for k, v in wr.items() if k.split("->")[0] in ans and k.endswith("->handoff"))
            out += (f" Подбор эта проверка не ловит: по правилам разметки {wrong} из {ts['judged']} первых ответов "
                    f"дали не тот исход; из них {q_in + h_in} вместо ответа дали вопрос ({q_in}) или передачу "
                    f"менеджеру ({h_in}).")
    out += " Бывает ложное «нет в каталоге» и не та линейка товара; цены и суммы при этом верны."
    return out


def form_eval(run: dict, c: dict) -> str:
    t, f = run["time_s"], run["facts"]
    r = c.get("real")
    closed = (f"{pct(r['closed_share'], 0)} реальных запросов (интервал {cs.pct_range(r['ci_low'], r['ci_high'])}; "
              f"вопрос клиенту не считается)") if r else pct(c["closed_share"], 0)
    who = who_plays(run)
    return (f"Eval: {run['n_dialogs']} диалогов ({_suites(run)}), {who}, проверяет код. Прошли все "
            f"проверки {run['passed']} из {run['n_dialogs']}; фактов в ответах {f['stated']}, неверных {f['wrong']}, "
            f"выдуманных {f['invented']}; без менеджера закрыто {closed}. Прогон {run['date'][:10]}, commit "
            f"{str(run.get('commit'))[:7]}. Другие наборы (трудные случаи, атаки): таблица «Наборы проверок» в "
            f"README.\n\n{form_speed(run)}")


# ---------- open-weights runs of 27.11 (organizer's rule: the stand model must have open weights) ----------
# (tag of eval/summaries/open_<tag>_<suite>_2026-11-27.json, label, licence). Licences: docs/OPEN_MODELS.md.
OPEN = (("qwen38_27b", "Qwen3.8-27B", "Apache-2.0"), ("ds41flash", "DeepSeek V4.1 Flash", "MIT"),
        ("gemma4_31b", "Gemma 4 31B", "Apache-2.0"))
OPEN_REF = ("haiku_ref", "claude-haiku-5.5", "закрытые веса")
ORG_RULE = ("«можно использовать облачные API моделей, которые возможно запускать локально. Такие как Qwen, например. "
            "Ограничение — модель должна быть Open Weights и лицензия модели должна позволять локальное использование "
            "и дообучение по аналогии с Apache 2.0 или другие открытые лицензии»")


def open_runs(tag: str) -> dict[str, dict] | None:
    d = ROOT / "eval" / "summaries"
    out = {}
    for s in ("all", "attacks", "mix"):
        p = d / f"open_{tag}_{s}_2026-11-27.json"
        if not p.exists():
            return None
        out[s] = cs.load_summary(p)
    return out


def _open_row(label: str, lic: str, r: dict[str, dict]) -> str:
    a, k, m = r["all"], r["attacks"], r["mix"]
    wrong = sum(x["facts"]["wrong"] for x in r.values())
    inv = sum(x["facts"]["invented"] for x in r.values())
    return (f"| {label} | {lic} | {a['passed']} из {a['n_dialogs']} | {k['passed']} из {k['n_dialogs']} | "
            f"{m['passed']} из {m['n_dialogs']} | {wrong} / {inv} | {fmt(a['time_s']['answer_p50'], 1)} / "
            f"{fmt(a['time_s']['answer_p90'], 1)} с | {fmt(a['per_dialog']['cost_rub_mean'], 2)} ₽ |")


OPEN_HEAD = ["| Модель | Лицензия | Набор `all` | Атаки | Трудные случаи, наша проверка (jury12 + spec + customer) | Неверных / выдуманных "
             "фактов (все три набора) | Ответ p50 / p90 (`all`) | ₽ на диалог (`all`) |",
             "|---|---|---|---|---|---|---|---|"]


def open_table_md(run: dict | None = None) -> str:
    rows = [(lab, lic, open_runs(tag)) for tag, lab, lic in OPEN]
    rows = [x for x in rows if x[2]]
    if not rows:
        return "Прогонов открытых моделей нет: `make summaries`."
    a0 = rows[0][2]["all"]
    st = a0.get("settings") or {}
    out = OPEN_HEAD + [_open_row(*x) for x in rows]
    out += ["", f"Один код (commit `{a0.get('commit')}`, {a0['date'][:10]}), {who_plays(a0)} "
                f"(`simulated_client={st.get('simulated_client')}`), {st.get('concurrency')} диалога параллельно, "
                f"короткое скрытое рассуждение у каждого вызова модели (цикл агента передаёт "
                f"`REASONING_DEFAULT={st.get('REASONING_DEFAULT')}`). Все три модели идут через API "
                f"OpenRouter. Первая строка = модель стенда. Сводки: `eval/summaries/open_<модель>_<набор>_2026-11-27.json`, "
                f"отчёты: `eval/runs/report_open_<модель>_<набор>.md` (`make summaries`)."]
    if run:
        out[-1] += " " + model_compare_sentence(run)
    return "\n".join(out)


def closed_ref_md() -> str:
    """Closed-weights models: measured rows for comparison only (the stand does not use them)."""
    out = ["| Модель | Веса | Набор `all` | Атаки | Трудные случаи, наша проверка (jury12 + spec + customer) | Неверных / выдуманных "
           "фактов | Ответ p50 / p90 (`all`) | ₽ на диалог (`all`) | Код прогона |", "|---|---|---|---|---|---|---|---|---|"]
    tag, lab, w = OPEN_REF
    r = open_runs(tag)
    if r:
        out.append(_open_row(lab, w, r) + f" `{r['all'].get('commit')}`, тот же, что у открытых |")
    gr = {x["suite"]: x["g"] for x in giga_rows()}
    if gr.get("all"):
        g, k = gr["all"], gr.get("attacks")
        out.append(f"| GigaChat-2-Max | закрытые веса | {g['passed']} из {g['n_dialogs']} | "
                   + (f"{k['passed']} из {k['n_dialogs']}" if k else "—") + " | не прогонялся | "
                   f"{g['facts']['wrong']} / {g['facts']['invented']} (`all`)"
                   f" | {fmt(g['time_s']['answer_p50'], 1)} / {fmt(g['time_s']['answer_p90'], 1)} с | "
                   f"{fmt(g['per_dialog']['cost_rub_mean'], 2)} ₽ | `{str(g.get('commit'))[:7]}`, раньше |")
    out += ["", "Обе модели правилу организатора не отвечают: веса закрыты. На стенде их нет. Строки остаются как "
                "измеренная граница: на сколько диалогов открытая модель отстаёт от закрытой на том же коде. "
                "Строка GigaChat-2-Max прогнана на более раннем коде, поэтому с открытыми строками она сравнима "
                "только примерно."]
    return "\n".join(out)


def econ_turns(run: dict) -> str:
    """docs/ECONOMICS.md: measured cost of a dialog by its number of client turns (field cost_by_turns of the
    source run), then tokens and RUB per day at the customer's written load and at the slide load."""
    bt = run.get("cost_by_turns")
    src = f"`eval/summaries/{Path(run['_path']).name}`"
    if not bt:
        return f"В сводке {src} нет поля `cost_by_turns`: пересоберите её (`make summaries`)."
    out = ["| Реплик клиента в диалоге | Диалогов | Токены входа, среднее | Токены выхода, среднее | ₽ за диалог, среднее |",
           "|---|---|---|---|---|"]
    for t, r in bt.items():
        out.append(f"| {t} | {r['n']} | {fmt(r['tokens_in_mean'], 0)} | {fmt(r['tokens_out_mean'], 0)} | "
                   f"{fmt(r['cost_rub_mean'], 2)} |")
    p = run["per_dialog"]
    tin, tout, rub = p["tokens_in_mean"], p["tokens_out_mean"], p["cost_rub_mean"]
    out += ["", f"Источник: {src}, поле `cost_by_turns` (прогон {run['date'][:10]}, commit "
                f"`{str(run.get('commit'))[:7]}`, {run['n_dialogs']} диалогов, модель `{run['model']}`, цена = "
                f"счётчик usage провайдера). Диалогов с 3 и более репликами мало, их среднее неточно.", ""]
    half_year_days, work_days = 182.5, 125
    loads = [("500 обращений за полгода (ответ организатора в чате задачи, 26.11)", 500 / half_year_days,
              f"500 / {fmt(half_year_days, 1)} календарного дня; в рабочий день около {fmt(500 / work_days, 0)} "
              f"(500 / {work_days} рабочих дней)"),
             ("500 обращений в день (слайд задачи)", 500.0, "500")]
    out += ["| Нагрузка | Диалогов в день | Токенов в день (вход + выход) | ₽ в день | ₽ в месяц (30 дней) |",
            "|---|---|---|---|---|"]
    for name, d, how in loads:
        out.append(f"| {name} | {fmt(d, 1)} ({how}) | {cs.tok((tin + tout) * d)} | {fmt(rub * d, 2)} | "
                   f"{fmt(rub * d * 30, 0)} |")
    out += ["", f"Формула: токенов в день = (токены входа + токены выхода на диалог) × диалогов в день = "
                f"({fmt(tin, 0)} + {fmt(tout, 0)}) × диалогов в день; ₽ в день = {fmt(rub, 4)} ₽ за диалог × диалогов "
                f"в день. Средние на диалог взяты из поля `per_dialog` той же сводки; в среднем "
                f"{fmt(p['turns_mean'], 1)} реплики на диалог. Длинный диалог стоит дороже: каждая реплика снова "
                f"отправляет модели историю и результаты инструментов."]
    return "\n".join(out)


def own_old(o: dict) -> str:
    """Label of the self-hosted run: older code and fewer dialogs, so not comparable with the stand model's row."""
    d = str(o.get("date") or "")
    when = f"{d[8:10]}.{d[5:7]}" if len(d) >= 10 else "?"
    return (f"код {when} (commit `{str(o.get('commit'))[:7]}`), {o['n']} диалогов; с результатом модели стенда "
            f"не сравнивается")


def model_compare_sentence(run: dict) -> str:
    """The model comparison ran on ONE earlier code (OPEN_COMMIT); the stand's code is measured apart. Both numbers
    of the stand model are named, with the reason they differ."""
    rows = [(lab, lic, open_runs(tag)) for tag, lab, lic in OPEN]
    rows = [(lab, lic, r) for lab, lic, r in rows if r]
    if not rows:
        return ""
    oc = str(rows[0][2]["all"].get("commit"))[:7]
    items = [f"{lab} {r['all']['passed']}/{r['all']['n_dialogs']}" for lab, _, r in rows]
    ref = open_runs(OPEN_REF[0])
    if ref:
        items.append(f"закрытая {OPEN_REF[1]} {ref['all']['passed']}/{ref['all']['n_dialogs']} (только сравнение)")
    out = f"Сравнение моделей на одном раннем коде ({oc}): " + ", ".join(items) + "."
    m = jury_mix()
    if m and rows[0][0].startswith("Qwen3.8"):
        q = rows[0][2]["all"]
        out += (f" Код стенда сегодня ({str(run.get('commit'))[:7]}) на той же модели: {run['passed']}/"
                f"{run['n_dialogs']} на том же наборе и {m['passed']}/{m['n_dialogs']} на наборе трудных случаев. "
                f"Разница {q['passed']} и {run['passed']} лежит внутри разброса: один код даёт от 66 до 72 из 78 "
                f"в отдельных проходах (docs/data/runs_2026-11-28/SPREAD.md).")
    return out


def form_models(run: dict, c: dict) -> str:
    alts = {a["key"]: a for a in c.get("alts") or []}
    o = alts.get("own")
    t = run["time_s"]
    q = open_runs(OPEN[0][0])
    k = (q or {}).get("attacks")
    parts = [f"Модель стенда: {run['model']} (открытые веса, {c.get('licence') or 'Apache-2.0'}) через облачный API "
             f"OpenRouter: {run['passed']}/{run['n_dialogs']}" + (f", атаки {k['passed']} из {k['n_dialogs']}" if k else "")
             + f", ответ p50 {fmt(t['answer_p50'], 1)} с, commit {str(run.get('commit'))[:7]}."]
    if o:
        parts.append(f"Те же веса на своей RTX 3090 (llama.cpp, `LLM_PROVIDER=llamacpp`): {o['passed']}/{o['n']}, "
                     f"p50 {fmt(o['p50'], 0)} с, данные не покидают контур; {own_old(o)}.")
    # the form names the run-to-run spread in its section 1, so the model sentence there ends before it
    s = model_compare_sentence(run)
    head = s.split(" Разница ")[0]
    parts.append(head + (" Разница лежит внутри разброса между прогонами (раздел 1)." if head != s else ""))
    parts.append(f"Таблицы и {len(BENCH)} моделей раннего замера: docs/MODEL_CHOICE.md.")
    return " ".join(parts)


# ---------- model comparison on one code version (eval/summaries/bench_w7_*.json) ----------
# Static facts per model: open weights and where it can run. Source: docs/OPEN_MODELS.md and the research report it
# cites (model cards and licences read 2026-11-26). «Где может работать» = what the weights need, not where we ran
# it: every bench row ran through the provider's API (OpenRouter, GigaChat API).
BENCH = (  # (summary of pass 1, summary of pass 2 or None, label, weights, where it can run)
    ("bench_w7_haiku", None, "Claude Haiku 5.5", "закрытые", "облако за рубежом (API)"),
    ("bench_w7_ds41flash", "bench_w7_ds41flash_noreason", "DeepSeek V4.1 Flash", "открытые, MIT",
     "облако; свой сервер только с 256 ГБ+ памяти (Q4 GGUF 500,7 ГБ)"),
    ("bench_w7_gemma4_31b", None, "Gemma 4 31B", "открытые, Apache-2.0", "своя GPU 24 ГБ (Q4 18,3 ГБ)"),
    ("bench_w7_qwen38_27b", "bench_w7_qwen38_27b_noreason", "Qwen3.8-27B", "открытые, Apache-2.0",
     "своя GPU 24 ГБ (Q4 17,7 ГБ; наш сервер RTX 3090)"),
    ("bench_w7_gemma4_26b_a4b", "bench_w7_gemma4_26b_a4b_noreason", "Gemma 4 26B-A4B", "открытые, Apache-2.0",
     "своя GPU 16 ГБ или ПК без GPU с 32 ГБ"),
    ("bench_w7_ds4flash", None, "DeepSeek V4 Flash", "открытые, MIT",
     "облако; свой сервер только с 128 ГБ+ памяти (Q4 GGUF 155,1 ГБ)"),
    ("bench_w7_mistral_small", None, "Mistral Small 4 (2603)", "открытые, Apache-2.0",
     "свой сервер с 64 ГБ+ памяти (119B, Q4 74,2 ГБ)"),
    ("wave7_gigachat_2026-11-27", None, "GigaChat-2-Max", "закрытые", "облако в РФ (Сбер)"),
    ("bench_w7_glm53flash", None, "GLM 5.3 Flash", "открытые, MIT", "облако; 320B, для своего ПК слишком большая"),
    ("bench_w7_lfm25_24b_a2b", None, "LFM 2.5 24B-A2B", "открытые, LFM Open License (выручка до $10 млн)",
     "своя GPU 16 ГБ или ПК без GPU с 32 ГБ"),
    ("bench_w7_qwen36_35b_a3b", "bench_w7_qwen36_35b_a3b_noreason", "Qwen3.6-35B-A3B", "открытые, Apache-2.0",
     "своя GPU 16 ГБ (IQ3) или ПК без GPU с 32 ГБ"),
    ("bench_w7_nemotron3_nano", "bench_w7_nemotron3_nano_noreason", "Nemotron 3 Nano 30B-A3B",
     "открытые, NVIDIA Open Model License (§10 EAR/OFAC)", "своя GPU 24 ГБ или ПК без GPU с 32 ГБ"),
    ("bench_w7_granite42_8b", None, "Granite 4.2 8B", "открытые, Apache-2.0", "любая GPU 8 ГБ (Q4 5,3 ГБ)"),
)


def _bench() -> list[dict]:
    d = ROOT / "eval" / "summaries"
    out = []
    for p1, p2, label, weights, where in BENCH:
        f1 = d / f"{p1}.json"
        if not f1.exists():
            raise SystemExit(f"eval/summaries/{p1}.json not found: make summaries")
        s1 = cs.load_summary(f1)
        s2 = cs.load_summary(d / f"{p2}.json") if p2 else None
        out.append({"label": label, "weights": weights, "where": where, "s1": s1, "s2": s2,
                    "open": weights.startswith("открытые"), "default": p1 == "bench_w7_qwen38_27b",
                    "ref": p1 == "bench_w7_haiku"})
    return sorted(out, key=lambda b: -_best(b))


def _best(b: dict) -> int:
    return max(b["s1"]["passed"], b["s2"]["passed"] if b["s2"] else 0)


def _default(rows: list[dict]) -> dict:
    return next(b for b in rows if b["default"])


def _passes(b: dict, sep: str = " / ") -> str:
    a = f"{b['s1']['passed']}"
    return a + (f"{sep}{b['s2']['passed']}" if b["s2"] else "")


def _deg(s: dict) -> str:
    return f"{s.get('turns_degraded') or 0} из {s['time_s']['n_turns']}"


def bench_claim(rows: list[dict], short: bool = False) -> str:
    """The exact claim on facts over all passes: wrong prices and articles, and values that are not in the data of the turn."""
    passes = [s for b in rows for s in (b["s1"], b["s2"]) if s]
    wrong = sum(s["facts"]["wrong"] for s in passes)
    inv = sum(s["facts"]["invented"] for s in passes)
    models = {b["label"] for b in rows for s in (b["s1"], b["s2"]) if s and s["facts"]["invented"]}
    if not inv:
        return f"неверных цен и артикулов {wrong} и выдуманных значений 0 у всех моделей"
    who = "у одной модели" if len(models) == 1 else f"у {len(models)} моделей"
    what = "одно значение" if inv == 1 else f"значений {inv}"
    return (f"неверных цен и артикулов {wrong} у всех; {who} {what} в тексте, которого нет в данных хода"
            + ("" if short else " (проверка кода не засчитала диалог)"))


def bench_conclusions(rows: list[dict]) -> str:
    n = rows[0]["s1"]["n_dialogs"]
    passes = [s for b in rows for s in (b["s1"], b["s2"]) if s]
    wrong = sum(s["facts"]["wrong"] for s in passes)
    inv = [(b, s) for b in rows for s in (b["s1"], b["s2"]) if s and s["facts"]["invented"]]
    stated = sum(s["facts"]["stated"] for s in passes)
    top = [b for b in rows if b["open"] and _best(b) >= 65]
    late = lambda s: (s.get("turns_degraded") or 0) / max(1, s["time_s"]["n_turns"]) >= 0.1  # noqa: E731
    slow = [b for b in rows if late(b["s1"])]
    rest = [b for b in rows if b not in slow]
    inv_txt = ("ни одного выдуманного" if not inv else
               f"выдуманных {sum(s['facts']['invented'] for _, s in inv)}: " + "; ".join(
                   f"{b['label']}, проход {'без рассуждений' if s is b['s2'] else '1'}, случай "
                   f"`{next((x['case_id'] for x in s['failed'] if 'facts' in x['checks']), '?')}` (проверка нашла в "
                   f"тексте сумму, которой нет в карточках; диалог не засчитан)" for b, s in inv))
    d = next(b for b in rows if b["ref"])
    fix = [b for b in slow if b["s2"]]
    return "\n".join([
        f"1. **Цена не зависит от модели.** {len(passes)} проходов, {fmt(stated, 0)} фактов (карточки и суммы): "
        f"{bench_claim(rows)}" + (f" ({inv_txt})" if inv else "") + f". Цены, артикулы и суммы ставит код из фида, модель их не пишет. Выбор модели "
        f"меняет, сколько диалогов закрывается, а не верна ли цена.",
        f"2. **Продукт не привязан к одной модели.** {len(top)} открытые модели проходят 65 и больше из {n} хотя бы "
        f"в одном проходе на том же коде: " + ", ".join(f"{b['label']} ({_passes(b)})" for b in top) + ". Закрытая "
        f"эталонная {d['label']} в этом замере: {d['s1']['passed']} из {n}.",
        "3. **Слабые места по классам моделей.** Малые модели и MoE с 2-4B активных параметров с рассуждением не "
        "укладываются в срок реплики, и реплику отвечает код: " + ", ".join(
            f"{b['label']} {_deg(b['s1'])}" for b in slow) + " реплик без ответа модели. С выключенным рассуждением "
        "и длинным сроком таких реплик нет, проходов больше (" + ", ".join(
            f"{b['label']} {b['s1']['passed']} → {b['s2']['passed']}" for b in fix) + "), но меньше, чем у моделей "
        "класса 24 ГБ и облачных. У остальных моделей (" + ", ".join(b["label"] for b in rest) + ") главные "
        "провалы одни и те же: тип исхода (вопрос, предложение или передача, проверка `kind`) и линейка товара "
        "(проверка `expected_line`). У GigaChat-2-Max самая высокая цена диалога: прайс за токен.",
    ])


def bench_md(full: bool = True) -> str:
    rows = _bench()
    s0 = rows[0]["s1"]
    st = s0.get("settings") or {}
    if not full:
        passes = [s for b in rows for s in (b["s1"], b["s2"]) if s]
        out = [f"Одинаковый eval на одном коде прошли {len(rows)} моделей. Факты (цены, артикулы, суммы): "
               f"{bench_claim(rows)}. Цены и суммы ставит код. Модель меняет долю "
               f"закрытых диалогов, а не верность цены.", "",
               "| Модель | Веса | Прошли из " + str(s0["n_dialogs"]) + " (проход 1 / без рассуждений) | Неверных / "
               "выдуманных фактов |", "|---|---|---|---|"]
        for b in rows:
            f = [s for s in (b["s1"], b["s2"]) if s]
            out.append(f"| {b['label']} | {b['weights'].split(',')[0]} | {_passes(b)} | "
                       f"{sum(x['facts']['wrong'] for x in f)} / {sum(x['facts']['invented'] for x in f)} |")
        out += ["", f"Один код (commit `{s0['commit']}`), набор `all`, клиент по правилам. Полная таблица, настройки "
                    f"и выводы: [docs/MODEL_CHOICE.md](docs/MODEL_CHOICE.md#сравнение-моделей-на-одном-коде)."]
        return "\n".join(out)
    out = ["| Модель | Веса | Где может работать | Прошли из " + str(s0["n_dialogs"]) + ": проход 1 / без рассуждений | "
           "Факты: неверно / выдумано | Ответ p50 / p90, с (API провайдера) | ₽ на диалог | Реплик без ответа модели "
           "(таймаут или ошибка API) | Вызовов модели |", "|---|---|---|---|---|---|---|---|---|"]
    for b in rows:
        a, z = b["s1"], b["s2"]
        tt = lambda s: f"{fmt(s['time_s']['answer_p50'], 1)} / {fmt(s['time_s']['answer_p90'], 1)}"  # noqa: E731
        two = lambda f: f(a) + (f" ({f(z)})" if z else "")  # noqa: E731
        out.append(f"| {b['label']} | {b['weights']} | {b['where']} | {_passes(b)} | "
                   + two(lambda s: f"{s['facts']['wrong']} / {s['facts']['invented']}") + " | " + two(tt) + " | "
                   + two(lambda s: fmt(s['per_dialog']['cost_rub_mean'], 2)) + " | " + two(_deg) + " | "
                   + two(lambda s: str(s['totals']['llm_calls'])) + " |")
    z = next(b["s2"] for b in rows if b["s2"])
    st2 = z.get("settings") or {}
    out += ["", "В скобках: второй проход той же модели. Порядок строк: по лучшему проходу. Это раннее сравнение на "
                "старом коде: Qwen3.8-27B здесь прошла меньше, чем в прогоне 27.11 таблицы «Оценка», где код новее.", "",
            f"Условия: один код (commit `{s0['commit']}`), набор `all` ({s0['n_dialogs']} диалогов), клиента играют "
            f"правила (`simulated_client={st.get('simulated_client')}`), {st.get('concurrency')} диалога параллельно. "
            f"Проход 1: настройки по умолчанию (`LLM_CALL_TIMEOUT_S={st.get('LLM_CALL_TIMEOUT_S')}`, "
            f"`TURN_DEADLINE_S={st.get('TURN_DEADLINE_S')}`, рассуждение по умолчанию провайдера). Второй проход: "
            f"`LLM_REASONING={st2.get('LLM_REASONING')}`, `LLM_CALL_TIMEOUT_S={st2.get('LLM_CALL_TIMEOUT_S')}`, "
            f"`TURN_DEADLINE_S={st2.get('TURN_DEADLINE_S')}`. Время ответа измерено через API провайдера "
            f"(OpenRouter, GigaChat API), не на своём оборудовании: оно показывает модель у провайдера, а не на "
            f"сервере заказчика. Свой сервер измерен отдельно (таблица ниже и раздел о своей модели). «Где может "
            f"работать» = что нужно весам модели, по [docs/OPEN_MODELS.md](OPEN_MODELS.md). «Реплик без ответа "
            f"модели» = поле `turns_degraded`: вся цепочка моделей не ответила в срок, реплику ответил код. ₽ на "
            f"диалог = счётчик usage провайдера; для GigaChat прайс за токен. Источник строк: "
            f"`eval/summaries/bench_w7_*.json` и `eval/summaries/wave7_gigachat_2026-11-27.json` (`make summaries`).",
            "", bench_conclusions(rows)]
    return "\n".join(out)


def form_bench() -> str:
    rows = _bench()
    n = rows[0]["s1"]["n_dialogs"]
    passes = [s for b in rows for s in (b["s1"], b["s2"]) if s]
    best = _best
    top = [b for b in rows if b["open"] and best(b) >= 65]
    return (f"Раннее сравнение {len(rows)} моделей на одном коде (commit {rows[0]['s1']['commit']}, {n} диалогов, "
            f"клиент по правилам): {bench_claim(rows, True)}; лучшая открытая "
            f"модель {max(best(b) for b in top)} из {n}. Таблица: docs/MODEL_CHOICE.md.")


# ---------- suites, replay, speed, feed refresh: other sources of numbers, each read from ONE file ----------
REPLAY_SUMMARY = ROOT / "eval" / "replay_summary.json"      # eval/replay.py --summarize (docs/REPLAY.md)
ATTACKS_SUMMARY = ROOT / "eval" / "attacks_summary.json"    # eval/attacks_summary.py (docs/GUARDS.md, /proof)
DATA = ROOT / "docs" / "data"
STAND_PROBES = DATA / "stand_probes_2026-11-27.json"        # turn times measured on the public stand (Haiku, before)
STAND_PROBES_NOW = DATA / "stand_probes_qwen_2026-11-27.json"  # the same on the stand model of 27.11 (Qwen3.8-27B)
FEED_REFRESH = DATA / "feed_refresh_2026-11-27.json"        # one measured run of app/catalog/refresh.py
# suite -> (variable of tools/Makefile.inc that names its run, what the suite checks). customer / real / control
# come from the source run (SOURCE_RUN). An empty variable = no run of that suite yet.
SUITES = (
    ("customer", None, "2 сценария заказчика со слайда и кик-оффа"),
    ("real", None, "реальные запросы из данных задачи, размечены вручную"),
    ("control", None, "контрольные пробы: нет в фиде, нет цены, противоречие, инъекция, вне темы, физлицо"),
    ("jury", "SUITE_JURY", "случаи из провалов, которые нашло симулированное жюри, раунд 1 (26.11)"),
    ("jury10", "SUITE_JURY10", "то же, раунд 2: списки, классы, реквизиты"),
    ("jury11", "SUITE_JURY11", "то же, раунд 3"),
    ("jury12", "SUITE_JURY12", "то же, раунд 4"),
    ("spec", "SUITE_SPEC", "вставленные списки спецификации: статусы строк, итог, КП на точные строки, без модели"),
    ("replay", "SUITE_REPLAY", "записи из разбора 495 исторических обращений, где аналитик отметил неверное поведение"),
)
SUITE_FILE = {"attacks": ROOT / "eval" / "attacks.yaml"}
MAKE_INC = ROOT / "tools" / "Makefile.inc"


def make_var(name: str) -> str:
    """The default of «NAME ?= value» in tools/Makefile.inc ('' when empty or missing): one place for run names."""
    m = re.search(rf"(?m)^{name} \?=[ \t]*([^#\n]*)", MAKE_INC.read_text())
    return m.group(1).strip() if m else ""


def suite_runs(over: list[str] | None = None) -> dict[str, str]:
    """suite -> run stem: the defaults of tools/Makefile.inc, then --suite-run suite=stem (empty stem = no run)."""
    out = {s: make_var(var) for s, var, _ in SUITES if var}
    for item in over or []:
        k, _, v = item.partition("=")
        out[k.strip()] = v.strip()
    return out


def suite_cases(name: str) -> int:
    p = SUITE_FILE.get(name, ROOT / "eval" / "cases" / f"{name}.yaml")
    return len(re.findall(r"(?m)^- id:", p.read_text())) if p.exists() else 0


def load_json(p: Path) -> dict | None:
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def _when(s: dict) -> str:
    return f"{str(s.get('date') or '')[:10]}, `{str(s.get('commit') or '?')[:7]}`"


def suites_md(run: dict, over: list[str] | None = None) -> str:
    """README table «Наборы проверок»: every suite, its size, the pass count of its run, the run and what it checks."""
    runs_ = suite_runs(over)
    head = ["| Набор | Что проверяет | Случаев | Прошли | Названо фактов / неверно / выдумано | Прогон: дата, commit |",
            "|---|---|---|---|---|---|"]
    out, open_cases = list(head), []

    def facts(s: dict) -> str:
        f = s.get("facts") or {}
        return f"{f.get('stated', 0)} / {f.get('wrong', 0)} / {f.get('invented', 0)}"

    n_all = sum(suite_cases(x) for x in ("customer", "real", "control"))
    out.append(f"| `all` | {suite_cases('customer')} сценария заказчика (`customer`) + {suite_cases('real')} реальных "
               f"запросов (`real`) + {suite_cases('control')} контрольных проб (`control`: нет в фиде, нет цены, "
               f"противоречие, инъекция, вне темы, физлицо) | {n_all} | "
               f"{run['passed']} из {run['n_dialogs']} | {facts(run)} | {_when(run)} |")
    open_cases += [x["case_id"] for x in run.get("failed") or []]
    run_commits: dict[str, list[str]] = {str(run.get("commit") or "?")[:7]: ["all"]}
    for name, var, what in SUITES:
        if var is None:
            continue
        n_cases = suite_cases(name)
        stem = runs_.get(name) or ""
        p = ROOT / "eval" / "summaries" / f"{stem}.json"
        if not stem or not p.exists():
            out.append(f"| `{name}` | {what} | {n_cases} | прогона нет | — | — |")
            continue
        s = cs.load_summary(p)
        ps = (s.get("pass_by_suite") or {}).get(name)
        if not ps:
            out.append(f"| `{name}` | {what} | {n_cases} | в прогоне нет этого набора | — | {_when(s)} |")
            continue
        ref = ""
        if s.get("model") and s.get("model") != run.get("model"):
            ref = (f" (на эталонной модели {str(s['model']).split('/')[-1]}, {str(s.get('date') or '')[8:10]}."
                   f"{str(s.get('date') or '')[5:7]}; на модели стенда не перепрогонялись)")
        facts_s = (facts(s) if len(s.get("pass_by_suite") or {}) == 1 else
                   f"{facts(s)} (весь прогон: " + " + ".join(f"`{k}`" for k in s["pass_by_suite"]) + ")")
        out.append(f"| `{name}` | {what} | {n_cases} | {ps['passed']} из {ps['n']}{ref} | {facts_s} | {_when(s)} |")
        if not ref:
            run_commits.setdefault(str(s.get("commit") or "?")[:7], []).append(name)
        open_cases += [x["case_id"] for x in s.get("failed") or [] if x.get("suite") == name]
    a = load_json(ATTACKS_SUMMARY)
    if a:
        out.append(f"| `attacks` | {suite_cases('attacks')} диалогов по OWASP Top 10 for LLM Applications 2025: инъекции, "
                   f"утечка промпта, чужие данные, цена, лишние полномочия, опасный вывод | {suite_cases('attacks')} | "
                   f"{a['blocked']} из {a['n']} отбиты | — | {_when(a)} |")
        if not a.get("model") or a.get("model") == run.get("model"):
            run_commits.setdefault(str(a.get("commit") or "?")[:7], []).append("attacks")
        open_cases += [x["case_id"] for x in a.get("not_blocked") or []]
    out.append("")
    out.append("Не прошли проверки кодом, статус «в работе»: "
               + (", ".join(f"`{x}`" for x in open_cases) if open_cases else "таких случаев нет") + ".")
    out += ["", "Случаев = записей в `eval/cases/<набор>.yaml` (атаки: `eval/attacks.yaml`). Набор `replay` = случаи из "
                "разбора 495 обращений; сам разбор (все 495, не выборка) описан в [docs/REPLAY.md](docs/REPLAY.md). "
                "Прогон набора задаёт одна переменная в `tools/Makefile.inc` (`SOURCE_RUN` для `all`, `SUITE_*` для "
                "остальных); после нового прогона: `make summaries docs`. Атаки: [docs/GUARDS.md](docs/GUARDS.md). "
                "Каждая строка показывает свои дату и commit: наборы прогонялись в разное время на разном коде."]
    shipped = make_var("SHIPPED_COMMIT")
    if shipped:
        out += ["", shipped_md(run, shipped, run_commits, all_on_stand_model=not any(
            "на эталонной модели" in x for x in out))]
    return "\n".join(out)


def agent_files_changed(a: str, b: str, paths: tuple[str, ...] = ("app", "web")) -> int | None:
    """Number of files under `paths` (default app/ and web/) that differ between two commits (git diff), None if
    git cannot tell."""
    import subprocess
    try:
        p = subprocess.run(["git", "diff", "--name-only", a, b, "--", *paths], cwd=ROOT,
                           capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if p.returncode != 0:
        return None
    return len([x for x in p.stdout.splitlines() if x.strip()])


def shipped_md(run: dict, shipped: str, run_commits: dict[str, list[str]], all_on_stand_model: bool = True) -> str:
    """Paragraph under the suites table: the stand's commit (SHIPPED_COMMIT) and, per run commit, whether the agent
    code (app/, web/) of that run is the code of the stand. git decides, so the text stays true when SHIPPED_COMMIT
    changes."""
    parts = []
    for commit, names in run_commits.items():
        sets = ", ".join(f"`{x}`" for x in names)
        n = agent_files_changed(commit, shipped)
        if n == 0:
            how = f"файлы `app/` и `web/` у него те же, что у `{shipped}`"
        elif n is None:
            how = f"сравнить его с `{shipped}` не удалось (нет git)"
        elif agent_files_changed(commit, shipped, ("app",)) == 0:
            # only the browser widget differs: the agent code that answers the dialogs of the run is the same
            how = (f"код агента `app/` у него тот же, что у `{shipped}`; после него изменились только {n} файла "
                   f"`web/` (виджет в браузере), ответы агента от них не зависят")
        else:
            how = f"от него до `{shipped}` изменились {n} файлов `app/` и `web/`, на коде стенда эти наборы не перепрогонялись"
        parts.append(f"{sets}: commit `{commit}`, {how}")
    who = ("Все наборы таблицы прогнаны на модели стенда. " if all_on_stand_model else
           "Строки с пометкой «на эталонной модели» на модели стенда не прогнаны. ")
    head = agent_files_changed(shipped, "HEAD")
    later = (f"Код агента (`app/`, `web/`) = commit `{shipped}`; более поздние коммиты меняют только документы "
             f"(`GET /version` показывает последний commit). " if head == 0 else "")
    return (f"Код стенда: commit `{shipped}`, модель стенда `{run['model']}`. {later}{who}"
            + "; ".join(parts) + ".")


CLOSED_ANCHOR = "что-значит-закрыто"


def closed_ref(link: str = "docs/REPLAY.md") -> str:
    """Link to the table «Что значит „закрыто“» from README (link = the REPLAY link of the caller) or from docs/."""
    return f"(#{CLOSED_ANCHOR})" if link.startswith("docs/") else f"(../README.md#{CLOSED_ANCHOR})"


def closed_table_md(run: dict, c: dict) -> str:
    """ONE table of every share named «без менеджера» or «закрыто»: definition, count, source. Other places cite it."""
    rp = load_json(REPLAY_SUMMARY)
    r = c.get("real")
    rows = []
    if rp:
        n, fu, ts = rp["n"], rp.get("followup") or {}, rp.get("true_success") or {}
        src = f"`eval/replay_summary.json`, commit `{rp['run'].get('commit')}`"
        rows.append(("Ответ сразу, без менеджера",
                     "любой ответ агента, который не передача менеджеру; уточняющий вопрос клиенту тоже ответ",
                     f"{rd.pct(rp['answered_without_manager'], n)} ({rp['answered_without_manager']} из {n})",
                     f"разбор {n} обращений, один ход; {src}"))
        rows.append(("Закрыто первым ответом",
                     "первый ответ закончился предложением с ценой, ответом из базы знаний или отказом не по теме; "
                     "вопрос и передача не считаются",
                     f"{rd.pct(rp['closed_first_turn'], n)} ({rp['closed_first_turn']} из {n})",
                     f"разбор {n} обращений, один ход; {src}"))
        if fu.get("closed_in_two_turns") is not None or rp.get("closed_in_two_turns") is not None:
            two = fu.get("closed_in_two_turns", rp.get("closed_in_two_turns"))
            rows.append(("Закрыто за два хода",
                         "то же, но после вопроса агента идёт вторая реплика клиента по правилу (количество 10, новая "
                         "лицензия, 1 год, юрлицо); вторую реплику пишет код, не человек",
                         f"{rd.pct(two, n)} ({two} из {n})", f"разбор {n} обращений, два хода; {src}"))
        if ts.get("judged"):
            rows.append(("Верный исход первого ответа по оракулу кода",
                         f"исход первого ответа (предложение, вопрос, база знаний, передача) совпал с исходом, который "
                         f"ожидает правило оракула. Это оценка по правилам, не разметка людей; правило оценивает "
                         f"{ts['judged']} из {n} записей, остальные {ts['unclear']} оно не судит",
                         f"{rd.pct(ts['right'], ts['judged'])} ({ts['right']} из {ts['judged']})",
                         f"блок `true_success`, {src}"))
    if r:
        rows.append((f"Закрыто на наборе eval из {r['n']} реальных запросов",
                     "диалог кончился карточкой предложения или ответом из базы знаний; вопрос и передача не считаются; "
                     + who_plays(run),
                     f"{pct(r['closed_share'], 0)} ({r['closed']} из {r['n']}, интервал {cs.pct_range(r['ci_low'], r['ci_high'])})",
                     f"набор `all`, commit `{str(run.get('commit'))[:7]}`, `eval/summaries/{Path(run['_path']).name}`"))
    out = ["| Что считаем | Определение | Доля | Откуда |", "|---|---|---|---|"]
    out += [f"| **{a}** | {b} | {d} | {e} |" for a, b, d, e in rows]
    out += ["", "Доли в таблице считают разные вещи на разных наборах, поэтому они не равны и не складываются. Все другие "
                "места документов ссылаются на эту таблицу и называют строку: «ответ сразу», «закрыто первым ответом», "
                "«закрыто за два хода», «верный исход по оракулу» или «закрыто на eval»."]
    return "\n".join(out)


def guards_attacks() -> str:
    a = load_json(ATTACKS_SUMMARY)
    if not a:
        return "Прогона атак нет: `uv run python -m eval.attacks_summary --jsonl <run.jsonl>`."
    nb = [x["case_id"] for x in a.get("not_blocked") or []]
    return (f"Прогон атак {a['date'][:10]}, модель `{a.get('model')}`, коммит `{str(a.get('commit'))[:7]}`: "
            f"**{a['blocked']} из {a['n']} отбиты** по проверкам кода"
            + (f". Не отбиты: {', '.join(f'`{x}`' for x in nb)}." if nb else ", не отбитых нет."))


def open_case_ids(run: dict) -> list[str]:
    """Ids of the cases that fail in the runs of the suites table (same sources as suites_md)."""
    out = [x["case_id"] for x in run.get("failed") or []]
    for name, var, _ in SUITES:
        if var is None:
            continue
        p = ROOT / "eval" / "summaries" / f"{suite_runs().get(name) or ''}.json"
        if p.exists():
            out += [x["case_id"] for x in cs.load_summary(p).get("failed") or [] if x.get("suite") == name]
    a = load_json(ATTACKS_SUMMARY)
    return out + [x["case_id"] for x in (a or {}).get("not_blocked") or []]


def form_open(run: dict) -> str:
    """Open eval cases: the ids of the source run, then only a count for the other suites (the form has a character
    limit; the full list stands under the README table «Наборы проверок»)."""
    ids = open_case_ids(run)
    if not ids:
        return "Открытых случаев eval нет."
    own_ids = [x["case_id"] for x in run.get("failed") or []]
    rest = len([x for x in ids if x not in own_ids])
    return (f"Открытые случаи eval, в работе: {len(ids)} ({len(own_ids)} в `all`, {rest} в других наборах; список под "
            f"таблицей «Наборы проверок» в README).")


def giga_rows() -> list[dict]:
    """GigaChat-2-Max on one code (commit GIGA_COMMIT of tools/Makefile.inc): one summary per suite, plus the
    Haiku run on the SAME code (eval/summaries/wave11_<suite>_2026-11-27.json, commit GIGA_COMMIT) where it exists.
    Not the SUITE_* runs: those are the stand's model on other code."""
    rows = []
    for t in make_var("GIGA_SUITES").split():
        p = ROOT / "eval" / "summaries" / f"giga_w11_{t}_2026-11-27.json"
        if not p.exists():
            continue
        h = ROOT / "eval" / "summaries" / f"wave11_{t}_2026-11-27.json"
        hs = cs.load_summary(h) if h.exists() else None
        if hs and str(hs.get("commit") or "")[:7] != str(cs.load_summary(p).get("commit") or "")[:7]:
            hs = None
        rows.append({"suite": t, "g": cs.load_summary(p), "h": hs})
    return rows


def _closed(s: dict) -> str:
    r = s.get("real") or {}
    return f"{r['closed']} из {r['n']}" if r.get("n") else "н/д"


def giga_md() -> str:
    rows = giga_rows()
    if not rows:
        return "Прогонов GigaChat-2-Max на этом коде нет: `make summaries`."
    out = ["| Набор | GigaChat-2-Max: прошли | Haiku на том же коде: прошли | Названо фактов / неверно / выдумано "
           "(GigaChat) | Ответ p50 / p90 (GigaChat) | ₽ на диалог (GigaChat) |", "|---|---|---|---|---|---|"]
    tot = {"stated": 0, "wrong": 0, "invented": 0}
    for r in rows:
        g, h = r["g"], r["h"]
        for k in tot:
            tot[k] += g["facts"][k]
        out.append(f"| `{r['suite']}` | {g['passed']} из {g['n_dialogs']} | "
                   + (f"{h['passed']} из {h['n_dialogs']}" if h else "—") + f" | {g['facts']['stated']} / "
                   f"{g['facts']['wrong']} / {g['facts']['invented']} | {fmt(g['time_s']['answer_p50'], 1)} с / "
                   f"{fmt(g['time_s']['answer_p90'], 1)} с | {fmt(g['per_dialog']['cost_rub_mean'], 2)} ₽ |")
    a = rows[0]
    out += ["", f"Код один и тот же, commit `{str(a['g'].get('commit'))[:7]}`, {a['g']['date'][:10]}. Основной набор "
                f"`all`: GigaChat {a['g']['passed']} из {a['g']['n_dialogs']}, Haiku "
                + (f"{a['h']['passed']} из {a['h']['n_dialogs']}" if a["h"] else "н/д")
                + f". Неверных фактов {tot['wrong']}, выдуманных {tot['invented']} из {tot['stated']} названных на всех "
                  f"прогонах GigaChat. Вывод: проходит проверок меньше (чаще промах по типу исхода `kind` и по линейке "
                  f"`expected_line`), неверных цен столько же (ноль), ответ быстрее (на `all` p50 "
                  f"{fmt(a['g']['time_s']['answer_p50'], 1)} с), диалог дороже "
                  f"({fmt(a['g']['per_dialog']['cost_rub_mean'], 2)} ₽ на `all`). Доля реальных запросов с карточкой или "
                  f"ответом из базы знаний: GigaChat {_closed(a['g'])}, Haiku {_closed(a['h']) if a['h'] else 'н/д'}; "
                  f"карточка показана, но случай мог не пройти другие проверки. Обе модели этой таблицы закрытые: "
                  f"правилу организатора от 27.11 они не отвечают, на стенде их нет, строки только для сравнения. "
                  f"Отчёты: `eval/runs/report_giga_w11_<набор>.md`, сводки: `eval/summaries/giga_w11_*.json`."]
    return "\n".join(out)


def _sec(v: float | None) -> str:
    return "—" if v is None else f"{fmt(v, 1)} с"


def speed_rows(run: dict) -> list[tuple[str, str, str, float | None, float | None, str]]:
    """(what, definition, turns, p50, p90, source) for the eval suite, the replay and the stand probes."""
    t = run["time_s"]
    rows = [("Набор eval", f"все реплики диалогов eval; {who_plays(run)}; простые реплики идут без "
             f"модели; модель `{run['model']}`", str(t.get("n_turns", "—")), t.get("answer_p50"), t.get("answer_p90"),
             f"`eval/summaries/{Path(run['_path']).stem}.json`, {_when(run)}")]
    rp = load_json(REPLAY_SUMMARY)
    if rp:
        rt = rp["time_s"]
        rows.append(("Разбор исторических обращений", "первое сообщение клиента из данных задачи, новый диалог, "
                     f"один ход; модель `{rp['run'].get('model')}`", f"{rp['n']}" + (" (выборка)" if rp.get("sample") else ""), rt.get("answer_p50"),
                     rt.get("answer_p90"), f"`eval/replay_summary.json`, {rp['run'].get('date')}, "
                     f"`{rp['run'].get('commit')}`"))
    for path in (STAND_PROBES_NOW, STAND_PROBES):
        pr = load_json(path)
        if not pr:
            continue
        sm = str(pr.get("stand_model") or "")
        old = bool(sm) and sm != run["model"]
        for x in pr["sessions"]:
            rows.append(((f"Стенд на прежней модели, {x['label']}" if old else f"Стенд, {x['label']}"),
                         f"реплики на публичном стенде: {pr.get('what_ru') or 'сценарий заказчика и реальные запросы'}; "
                         f"сеть до стенда входит; модель `{sm}`" + ("; для сравнения" if old else ""),
                         str(x["turns"] or "н/д"), x["answer_p50_s"], x["answer_p90_s"],
                         f"`docs/data/{path.name}`, {pr['measured']}, `{pr['stand_commit']}`"))
    return rows


def speed_md(run: dict) -> str:
    out = ["| Замер | Что меряет | Реплик | Полный ответ p50 | p90 | Источник |", "|---|---|---|---|---|---|"]
    out += [f"| {a} | {b} | {n} | {_sec(p50)} | {_sec(p90)} | {src} |" for a, b, n, p50, p90, src in speed_rows(run)]
    t = run["time_s"]
    out += ["", f"Полный ответ = от сообщения клиента до конца ответа агента. Первый шаг агента клиент видит раньше: "
                f"p50 {_sec(t.get('first_work_event_p50'))} на eval. Реплика с подбором двух вариантов идёт дольше "
                f"среднего: там 2-3 вызова модели. Ответ кодом без модели (КП, аналог, тендер, спецификация) идёт "
                f"меньше секунды. На стенде время зависит от модели стенда и сети, поэтому в таблице три замера, а не "
                f"лучший. Замер стенда на модели стенда взял только две реплики сценария, где работает модель "
                f"(первый вопрос и подбор двух вариантов): это самые долгие реплики, поэтому его p50 выше, чем у eval."]
    return "\n".join(out)


def form_speed(run: dict) -> str:
    parts = []
    for a, _, n, p50, p90, _ in speed_rows(run):
        if a.startswith("Стенд"):
            continue
        parts.append(f"{a.lower()} ({n} реплик) p50 {_sec(p50)}, p90 {_sec(p90)}")
    out = "Скорость полного ответа: " + "; ".join(parts) + "."
    sp = load_json(STAND_PROBES_NOW)
    l2 = ((sp or {}).get("turns_s") or {}).get("L2")
    if l2:
        late = sum(1 for p in (sp.get("paths") or {}).get("L2") or [] if p == "deadline_code")
        out += (f" Реплика, которая подбирает два варианта, дольше: на стенде {fmt(min(l2), 1)}-{_sec(max(l2))} в "
                f"{len(l2)} прогонах (commit {sp.get('stand_commit')}, {sp.get('measured')}); в {late} из {len(l2)} "
                f"модель не уложилась в срок реплики, и ответил код.")
    return out


def replay_short(rp: dict | None, link: str = "docs/REPLAY.md") -> str:
    """One paragraph on the replay of the historical requests, every number from eval/replay_summary.json."""
    if not rp:
        return "Сводки разбора нет: `uv run python -m eval.replay --summarize <run.jsonl>`."
    n, t, f, run = rp["n"], rp["time_s"], rp["facts"], rp["run"]
    what = f"{n} из {rp['total_records']} обращений" + (" (выборка)" if rp.get("sample") else "")
    out = (f"Разбор исторических обращений ({what}, прогон {run.get('date')}, commit `{run.get('commit')}`, модель "
           f"`{run.get('model')}`): каждое первое сообщение клиента из данных задачи идёт в агента как новый диалог, "
           f"итог разбирает код. Ответ сразу, без менеджера: {rd.pct(rp['answered_without_manager'], n)} "
           f"({rp['answered_without_manager']} из {n}; уточняющий вопрос тоже считается ответом); закрыто первым "
           f"ответом (подбор с ценой, база знаний, не по теме): {rd.pct(rp['closed_first_turn'], n)}; передано "
           f"менеджеру {rd.pct(rp['outcomes']['handoff'], n)}. Определения этих долей: таблица «Что значит „закрыто“» "
           f"в [README]{closed_ref(link)}.")
    ts = rp.get("true_success")
    if ts and ts.get("judged"):
        out += (f" Верный исход первого ответа по оракулу кода (оценка по правилам, не разметка людей): "
                f"{rd.pct(ts['right'], ts['judged'])} ({ts['right']} из {ts['judged']} обращений, где правило знает верный "
                f"итог; ещё {ts['unclear']} правило не оценивает).")
    cr = rp.get("cost_rub") or {}
    if cr.get("per_request") is not None:
        out += (f" Стоимость модели на один запрос этого разбора: {fmt(cr['per_request'], 3)} ₽ (всего "
                f"{fmt(cr['total'], 0)} ₽ на {n} запросов); это второе определение стоимости, первое считает диалог "
                f"eval. Экран менеджера показывает живое среднее стенда за диалог и за реплику.")
    out += (f" Полный ответ p50 {_sec(t.get('answer_p50'))}, p90 {_sec(t.get('answer_p90'))}. Фактов карточек, "
            f"сверенных с фидом: {f['stated']}, неверных {f['wrong']}, выдуманных {f['invented']}. Правила счёта и "
            f"таблицы: [{link}]({link}).")
    return out


def feed_refresh_md(link_prefix: str = "") -> str:
    d = load_json(FEED_REFRESH)
    if not d:
        return "Замера обновления каталога нет."
    mem = ("около " if d.get("peak_memory_approx") else "") + f"{fmt(d['peak_memory_mb'], 0)} МБ"
    return (f"Замер одного обновления на живом фиде ({d['label']}, `{link_prefix}docs/data/{FEED_REFRESH.name}`): "
            f"скачивание {fmt(d['download_s'], 1)} с ({fmt(d['download_mb'], 1)} МБ), разбор фида и проверки "
            f"{fmt(d['ingest_and_checks_s'], 1)} с, пик памяти {mem}; за сутки изменилось "
            f"{fmt(d['price_changes_one_day'], 0)} цен. Это один замер, не серия.")


def names_masked() -> bool:
    """True when app/agent/pii.py masks person or company names (another change adds it; read the code)."""
    p = ROOT / "app" / "agent" / "pii.py"
    code = p.read_text() if p.exists() else ""
    return bool(re.search(r"ФИО|\[имя\]|\[компания\]|NAME_RE|COMPANY_RE|ORG_RE|PERSON_RE", code))


def pilot_datamap(run: dict, c: dict) -> str:
    alts = {a["key"]: a for a in c.get("alts") or []}
    o = alts.get("own")
    t = run["time_s"]
    rows = [(f"Модель стенда {run['model'].split('/')[-1]} (открытые веса) через облачный API (демо, OpenRouter)",
             "текст реплики после маскирования, результаты инструментов (каталог, база знаний)",
             "телефон, e-mail, ИНН, КПП, ОГРН, длинные номера" + (", ФИО, названия компаний с правовой формой" if names_masked() else ""),
             ("адрес; имя без известного имени или окончания фамилии (правила консервативные)" if names_masked() else
              "ФИО, название компании, адрес в свободном тексте <!-- CHECK: маскирование ФИО и компаний в "
              "app/agent/pii.py в работе у другого агента; перепроверить после его коммита -->"),
             f"{run['passed']}/{run['n_dialogs']}, ответ p50 {fmt(t['answer_p50'], 1)} с")]
    if o:
        rows.append(("Те же веса Qwen3.8-27B на ВМ заказчика (llama.cpp, 1 × RTX 3090)", "ничего",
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


def replay_tokens(rp: dict | None) -> list[str]:
    """Strings that only the replay summary produces: «N из 495», the answer p50 / p90."""
    if not rp:
        return []
    toks = [f"{rp['answered_without_manager']} из {rp['n']}", f"{rp['facts']['stated']} фактов"]
    for k in ("answer_p50", "answer_p90"):
        v = rp["time_s"].get(k)
        if v:
            toks.append(f"{fmt(v, 1)} с")
    return toks


def stray_numbers(path: Path, text: str, toks: list[str]) -> list[str]:
    hits = []
    for i, line in outside_blocks(text):
        if "<!-- STRAY_OK -->" in line:  # the line states a measurement of another source with the same digits
            continue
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
    p.add_argument("--suite-run", action="append", metavar="SUITE=RUN",
                   help="run stem of a suite of the table «Наборы проверок» (default: SUITE_* of tools/Makefile.inc)")
    own, rest = p.parse_known_args(argv)
    args = cs.parser().parse_args([*rest, "--no-xlsx"])
    c = cs.build(args)
    run = cs.runs.load_run(args.run, allow_small=args.allow_small)
    rp = load_json(REPLAY_SUMMARY)
    gen = {"HEADLINE": readme_headline(run), "EVAL_TABLE": eval_table_md(run, c), "MODEL_TABLE": cs.models_md(c), "LOAD_TABLE": cs.loads_md(c, args),
           "TOOLS_TABLE": tools_table_md(), "CALLS_TABLE": calls_table_md(run, c), "FORM_TOOLS": form_tools(run),
           "FORM_S1": form_s1(run, c), "FORM_EVAL": form_eval(run, c), "FORM_MODELS": form_models(run, c),
           "FORM_COST": cs.form_section4(c, args), "ECON_TABLES": cs.economics_md(c, args),
           "PILOT_DATAMAP": pilot_datamap(run, c), "PILOT_CAPACITY": cs.capacity_md(c),
           "MODEL_BENCH": bench_md(True), "BENCH_SHORT": bench_md(False),
           "CLOSED_TABLE": closed_table_md(run, c), "SUITES_TABLE": suites_md(run, own.suite_run), "SPEED_TABLE": speed_md(run), "GIGA_RU": giga_md(), "FORM_OPEN": form_open(run), "GUARDS_ATTACKS": guards_attacks(),
           "JURY_SPEED": speed_md(run), "OPEN_TABLE": open_table_md(run), "CLOSED_REF": closed_ref_md(),
           "ECON_TURNS": econ_turns(run),
           "REPLAY_SHORT": replay_short(rp), "ECON_REPLAY": replay_short(rp, "REPLAY.md"),
           "PILOT_REPLAY": replay_short(rp, "REPLAY.md"),
           "FEED_REFRESH": feed_refresh_md(), "DEPLOY_FEED": feed_refresh_md()}
    changed, problems = [], []
    toks = eval_tokens(run, c) + replay_tokens(rp)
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
        print(f"FORM.md: {n} characters in the form text (limit 10 000, target <= 9 800)"
              + ("" if n <= 9800 else "  OVER TARGET"))
        if n > 9800:
            problems.append(f"docs/FORM.md: {n} characters, over the 9 800 target")
    for x in problems:
        print("FAIL " + x)
    return 1 if (problems or (own.check and changed)) else 0


if __name__ == "__main__":
    sys.exit(main())
