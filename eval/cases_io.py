"""Load eval cases. Real cases hold only a record id; the text and page URL come from data/chats at run time."""
from __future__ import annotations

from pathlib import Path

import yaml

from eval.tools.chat_records import CHATS_DIR, first_message, load_records

CASES_DIR = Path(__file__).parent / "cases"
SUITES = ("customer", "real", "control")

LONG_FILLER = (
    "Добрый день. Пишу от имени небольшой проектной организации, у нас в штате инженеры, бухгалтерия и отдел "
    "кадров. Последние несколько лет мы работали на старом оборудовании, сейчас обновили рабочие места и "
    "переносим документооборот. Часть сотрудников работает удалённо, часть в офисе, отчётность сдаём в "
    "электронном виде, поэтому нам важно, чтобы электронная подпись работала без сбоев. Раньше подпись "
    "настраивал приходящий специалист, но он больше с нами не работает, и документы по старым лицензиям "
    "найти не удалось. Бухгалтер говорит, что срок прежней лицензии уже истёк. "
)


def long_text() -> str:
    tail = "Короче, вопрос: нужен КриптоПро CSP 5.0, бессрочная лицензия на 1 рабочее место. Сколько стоит?"
    body = LONG_FILLER * 3
    return (body[: 1900 - len(tail) - 1] + " " + tail)[:1990]


def resolve(case: dict, records: dict) -> dict:
    c = dict(case)
    if c.get("first_file") == "long_text":
        c["first"] = long_text()
    if c.get("record"):
        r = records.get(str(c["record"]))
        if r is None:
            c["first"] = None
            c["load_error"] = f"record {c['record']} not found in {CHATS_DIR}"
            return c
        c["first"] = r.text[: int(c["first_chars"])].strip() if c.get("first_chars") else first_message(r.text)
        c["page_url"] = r.page_url or None
        c["category_tag"] = r.category
    return c


def load_cases(suite: str = "all", chats_dir: str | Path = CHATS_DIR) -> list[dict]:
    names = SUITES if suite == "all" else tuple(s.strip() for s in suite.split(","))
    records = None
    out: list[dict] = []
    for s in names:
        raw = yaml.safe_load((CASES_DIR / f"{s}.yaml").read_text(encoding="utf-8")) or []
        for case in raw:
            case.setdefault("suite", s)
            if case.get("record") and records is None:
                records = {r.id: r for r in load_records(chats_dir)}
            out.append(resolve(case, records or {}))
    return out
