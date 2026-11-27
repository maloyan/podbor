"""Rewrite the number blocks of docs/REPLAY.md from eval/replay_summary.json, so the doc cannot drift.

USAGE
    uv run python tools/replay_doc.py            # write the blocks
    uv run python tools/replay_doc.py --check    # exit 1 if a block differs from the summary
    make replay-doc

Blocks (the text between the markers is replaced, the markers stay):
    <!-- REPLAY_NUMBERS --> ... <!-- /REPLAY_NUMBERS -->   run, outcomes, times, cost, facts, second turn, manager time
    <!-- REPLAY_DEMAND --> ... <!-- /REPLAY_DEMAND -->     top rows of the three demand tables
The summary holds numbers, record ids, codes and catalog names only (eval/replay.py checks it before the write).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "docs" / "REPLAY.md"
SUMMARY = ROOT / "eval" / "replay_summary.json"
OUT_RU = {"offer": "подбор с ценой", "question": "уточняющий вопрос", "kb": "ответ из базы знаний",
          "handoff": "передано менеджеру", "refusal": "не по теме магазина", "unpriced_card": "карточка без цены",
          "degraded": "ответ кодом без модели (сбой модели)", "error": "ошибка", "other": "прочее",
          "timeout_fallback": "общий ответ по лимиту времени (не вопрос)"}
REASON_RU = {"no_price": "нет цены", "not_in_catalog": "нет в каталоге", "special_terms": "особые условия",
             "tender": "тендер / госзакупка", "documents": "доп. документы", "client_request": "клиент просит оператора",
             "low_confidence": "низкая уверенность", "checker_fallback": "ответ не прошёл проверку",
             "model_unavailable": "модель недоступна", "not_in_feed": "нет в фиде"}
ORACLE_RU = {"offer": "нужен подбор с ценой", "offer_or_question": "подбор или уточнение", "handoff": "нужен менеджер",
             "kb": "нужен ответ из базы знаний"}


def pct(n: int | float | None, d: int | None = None) -> str:
    if n is None:
        return "-"
    v = n / d if d else n
    return f"{int(v * 100 + 0.5)} %"  # half up, as Math.round on the manager screen


def ru(v: float | None, digits: int | None = None) -> str:
    if v is None:
        return "-"
    return (f"{v:.{digits}f}" if digits is not None else str(v)).replace(".", ",")


def sec(v: float | None) -> str:
    return "-" if v is None else f"{v:.1f} с".replace(".", ",")


def numbers_md(s: dict) -> str:
    n, run, t, c, f = s["n"], s["run"], s["time_s"], s["cost_rub"], s["facts"]
    L = [f"- Прогон {run.get('date')}, модель `{run.get('model')}`, код `{run.get('commit')}`, обращений {n} из "
         f"{s['total_records']}" + (" (**выборка**, не все обращения)" if s.get("sample") else "") + "."]
    L += [f"- Ответ сразу, без менеджера: **{pct(s['answered_without_manager'], n)}** ({s['answered_without_manager']}"
          f" из {n}; «ответ сразу»); закрыто в первом ответе (подбор с ценой, база знаний, не по теме; «закрыто первым "
          f"ответом»): {pct(s['closed_first_turn'], n)}. Определения всех долей: таблица «Что значит „закрыто“» в "
          f"[README](../README.md#что-значит-закрыто).",
          f"- Время: первый шаг агента p50 {sec(t['first_step_p50'])}, полный ответ p50 {sec(t['answer_p50'])}, "
          f"p90 {sec(t['answer_p90'])}. Сейчас менеджер отвечает примерно через 2 минуты (слова заказчика).",
          f"- Без вызова модели: {pct(s.get('no_model_share'))}; вызовов модели на обращение {ru(c['calls_per_request'])}; "
          f"стоимость {ru(c['per_request'], 2)} ₽ на обращение, {ru(c['total'], 2)} ₽ за прогон.",
          f"- Факты карточек, сверенные с фидом кодом: {f['stated']}, неверных {f['wrong']}, выдуманных {f['invented']}."]
    if f.get("items"):
        L.append("  Неверные: " + ", ".join(f"#{i['record']} ({i['field']})" for i in f["items"][:10]) + ".")
    L += ["", "| Итог первого ответа | Обращений | Доля |", "|---|---|---|"]
    L += [f"| {OUT_RU[k]} | {v} | {pct(v, n)} |" for k, v in s["outcomes"].items() if v]
    L += ["", "| Причина передачи | Обращений |", "|---|---|"]
    L += [f"| {REASON_RU.get(k, k)} | {v} |" for k, v in s["handoff_reasons"].items()] or ["| нет | 0 |"]
    ts = s.get("true_success")
    if ts:
        L += ["", f"- Верный итог первого ответа ({ts.get('method')}): **{pct(ts.get('right_share'))}** "
              f"({ts['right']} из {ts['judged']} обращений, где правило кодом знает верный итог; ещё {ts['unclear']} "
              f"правило не оценивает). Верно закрыто (подбор с ценой или база знаний): {ts.get('closed_right')}.",
              "", "| Что нужно по правилу | Обращений | Верно |", "|---|---|---|"]
        L += [f"| {ORACLE_RU[k]} | {v.get('n', 0)} | {v.get('right', 0)} |"
              for k, v in (ts.get("by_class") or {}).items() if k in ORACLE_RU]
    fu = s.get("followup")
    if fu:
        L += ["", f"- Второй ход клиента (по правилу: 10 лицензий, новая, 1 год, юрлицо) для {fu['n']} уточнений: "
              f"закрыто {fu['closed']}; за два хода закрыто {fu['closed_in_two_turns']} из {n} "
              f"({pct(fu['closed_in_two_turns_share'])})."]
    m = s["manager_time"]
    L += ["", f"- Время менеджеров (формула, не обещание): закрыто без менеджера {m['closed_without_manager']} × "
          f"{m['inputs']['minutes_per_request']} мин на обращение = {m['manager_minutes_saved']} мин; ответ сразу "
          f"{m['answered_at_once']} × {m['inputs']['first_answer_wait_min']} мин ожидания = {m['wait_minutes_removed']} мин."
          " Оба входа названы заказчиком на старте; поменяйте их, и число пересчитается."]
    flags = s.get("flags") or {}
    if flags:
        L += ["", "- На ручную проверку: " + "; ".join(f"{k}: " + ", ".join(f"#{x}" for x in v[:8])
                                                     for k, v in flags.items()) + "."]
    return "\n".join(L)


def demand_md(s: dict) -> str:
    d = s["demand"]
    L = [f"Спрашивают, а цены нет ({d['no_price_requests']} обращ.):", "", "| Линейка | Вендор | Раз |", "|---|---|---|"]
    L += [f"| {r['name'] or '-'} | {r['vendor'] or '-'} | {r['count']} |" for r in d["no_price"][:10]] or ["| нет | | 0 |"]
    L += ["", f"Спрашивают, а в каталоге нет ({d['outside_requests']} обращ.; ещё {d.get('not_in_catalog_unnamed', 0)}"
          " без названия из справочников каталога):", "", "| Продукт | Вендор | Класс | Раз |", "|---|---|---|---|"]
    L += [f"| {r['product'] or '-'} | {r['vendor'] or '-'} | {r['class_title'] or 'вендор есть, продукта нет'} | "
          f"{r['count']} |" for r in d["outside"][:10]] or ["| нет | | | 0 |"]
    L += ["", f"Страниц магазина, которых нет в фиде: {d.get('feed_gap_requests', 0)} обращ.",
          "", f"База знаний: без ответа {d['kb_no_answer']} обращ.; частые темы с ответом:", "",
          "| Запись | Тема | Раз |", "|---|---|---|"]
    L += [f"| `{r['id']}` | {r['title'] or '-'} | {r['count']} |" for r in d["kb_topics"][:10]] or ["| нет | | 0 |"]
    return "\n".join(L)


BLOCKS = {"REPLAY_NUMBERS": numbers_md, "REPLAY_DEMAND": demand_md}


def render(text: str, s: dict) -> str:
    for name, fn in BLOCKS.items():
        rx = re.compile(rf"<!-- {name} -->.*?<!-- /{name} -->", re.S)
        if not rx.search(text):
            raise SystemExit(f"{DOC}: marker <!-- {name} --> missing")
        body = fn(s)
        text = rx.sub(lambda m: f"<!-- {name} -->\n{body}\n<!-- /{name} -->", text)
    return text


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--summary", default=str(SUMMARY))
    a = ap.parse_args()
    s = json.loads(Path(a.summary).read_text(encoding="utf-8"))
    old = DOC.read_text(encoding="utf-8")
    new = render(old, s)
    if a.check:
        if new != old:
            print(f"{DOC} is out of date: run make replay-doc")
            return 1
        return 0
    DOC.write_text(new, encoding="utf-8")
    print(f"wrote {DOC}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
