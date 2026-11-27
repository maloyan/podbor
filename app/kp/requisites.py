"""Customer requisites of the КП draft: company name, ИНН, КПП (the «Заказчик» row of the template).

The organizer (task chat, 11-26): «поля для КП нужны те же что и для оформления заказа (ИНН, КПП, название
компании) - используется для графы Заказчик». Code checks every field; the model never sees them
(152-ФЗ rule of the task owner: no client data to a cloud model).
"""
from __future__ import annotations

import re

INN10_W = (2, 4, 10, 3, 5, 9, 4, 6, 8)
INN12_W1 = (7, 2, 4, 10, 3, 5, 9, 4, 6, 8)
INN12_W2 = (3, 7, 2, 4, 10, 3, 5, 9, 4, 6, 8)
KPP_RE = re.compile(r"^\d{4}[0-9A-Z]{2}\d{3}$")
COMPANY_MIN, COMPANY_MAX = 2, 200
SPACES_RE = re.compile(r"[\s ]+")
CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


def _check(digits: str, weights: tuple[int, ...]) -> int:
    return sum(int(d) * w for d, w in zip(digits, weights)) % 11 % 10


def clean_inn(inn: str | None) -> str:
    return re.sub(r"[\s -]", "", str(inn or ""))


def inn_error(inn: str | None) -> str | None:
    """None for a valid ИНН: 10 digits (organization) or 12 digits (ИП), with the check digits of ФНС."""
    v = clean_inn(inn)
    if not v:
        return "Укажите ИНН"
    if not v.isdigit() or len(v) not in (10, 12):
        return "ИНН: 10 или 12 цифр"
    if len(v) == 10:
        ok = _check(v[:9], INN10_W) == int(v[9])
    else:
        ok = _check(v[:10], INN12_W1) == int(v[10]) and _check(v[:11], INN12_W2) == int(v[11])
    return None if ok else "ИНН с ошибкой: не сходится контрольное число"


def kpp_error(kpp: str | None) -> str | None:
    v = str(kpp or "").strip().upper()
    if not v:
        return "Укажите КПП"
    if not KPP_RE.match(v):
        return "КПП: 9 знаков, например 773601001"
    return None


LABEL_TAIL_RE = re.compile(r"[\s,;:№#.\-–—]*\b(?:ИНН|КПП|ОГРН\w*)\b[\s,;:№#.\-–—]*$", re.IGNORECASE)


def clean_company(company: str | None) -> str:
    """The company name without the control characters and without the label words that stood next to the numbers
    («ООО Ромашка ИНН 7707…» parsed as «ООО Ромашка ИНН»; wave 14, R05)."""
    name = SPACES_RE.sub(" ", CONTROL_RE.sub(" ", str(company or ""))).strip()
    prev = None
    while prev != name:
        prev = name
        name = LABEL_TAIL_RE.sub("", name).strip(" ,;:")
    return name


def validate(company: str | None, inn: str | None, kpp: str | None) -> tuple[dict | None, dict[str, str]]:
    """(clean requisites, {} ) or (None, {field: Russian error}). A 12-digit ИНН (ИП) needs no КПП: it is dropped."""
    errs: dict[str, str] = {}
    name = clean_company(company)
    if len(name) < COMPANY_MIN:
        errs["company"] = "Укажите название компании"
    elif len(name) > COMPANY_MAX:
        errs["company"] = f"Название: не больше {COMPANY_MAX} знаков"
    v_inn = clean_inn(inn)
    e = inn_error(v_inn)
    if e:
        errs["inn"] = e
    v_kpp: str | None = str(kpp or "").strip().upper() or None
    if len(v_inn) == 12 and not e:
        v_kpp = None
    elif len(v_inn) != 12:
        e = kpp_error(v_kpp)
        if e:
            errs["kpp"] = e
    if errs:
        return None, errs
    return {"company": name, "inn": v_inn, "kpp": v_kpp}, {}


def customer_line(req: dict) -> str:
    """«Заказчик: ООО «Ромашка», ИНН 7707083893, КПП 773601001» (no КПП for an ИП)."""
    parts = [f"Заказчик: {req['company']}", f"ИНН {req['inn']}"]
    if req.get("kpp"):
        parts.append(f"КПП {req['kpp']}")
    return ", ".join(parts)
