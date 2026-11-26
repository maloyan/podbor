"""Russian origin flag with a visible source. No guess: unknown = not confirmed.

Sources, in this order:
1. The param «Номер записи в реестре отечественного ПО» of the offer.
2. A feed category whose name has «(Импортозамещение)».
3. The table russian_vendors.yaml (exact vendor strings of the feed).
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import yaml

REGISTRY_PARAM = "Номер записи в реестре отечественного ПО"
REGISTRY_URL = "https://reestr.digital.gov.ru/reestr/"
IMPORT_MARK = "(Импортозамещение)"
_NONE = {"другое или отсутствует", "не определено", ""}


@lru_cache(maxsize=1)
def vendor_table() -> dict[str, str]:
    """Map: exact feed vendor string -> display name."""
    data = yaml.safe_load((Path(__file__).with_name("russian_vendors.yaml")).read_text(encoding="utf-8"))
    return {v["vendor"]: v["name"] for v in data["vendors"]}


def registry_numbers(params: dict[str, list[str]] | None) -> list[str]:
    vals = (params or {}).get(REGISTRY_PARAM, [])
    return [v.strip() for v in vals if v and v.strip().lower() not in _NONE]


def is_russian(vendor: str, category_path: str | None, params: dict[str, list[str]] | None) -> tuple[bool, str | None]:
    """Return (True, source text) when a source confirms Russian origin, else (False, None)."""
    nums = registry_numbers(params)
    if nums:
        return True, f"реестр отечественного ПО, запись №{nums[0]} ({REGISTRY_URL})"
    if category_path and IMPORT_MARK in category_path:
        leaf = [p for p in category_path.split(" / ") if IMPORT_MARK in p][-1]
        return True, f"категория витрины «{leaf}»"
    name = vendor_table().get((vendor or "").strip())
    if name:
        return True, f"производитель {name}: российский разработчик (russian_vendors.yaml; проверка: {REGISTRY_URL})"
    return False, None
