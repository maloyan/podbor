"""Russian origin flag with a visible source for the client. No guess: unknown = not confirmed.

Sources, in this order:
1. The param «Номер записи в реестре отечественного ПО» of the offer.
   Title «Запись № N в реестре российского ПО», URL = the registry filter by record number
   (https://reestr.digital.gov.ru/reestr/?PROD_REESTR_NUM=369 opens the Astra Linux record; checked 2026-11-26).
2. A feed category whose name has «(Импортозамещение)».
3. The table russian_vendors.yaml (exact vendor strings of the feed).
   Title «<Vendor> — российский вендор (перечень поставщика; номера записи в реестре российского ПО в фиде нет)»,
   URL = the registry filter by product name (?PROD_NAME=Kaspersky lists the Kaspersky records; checked 2026-11-26).
The source text is a sentence for the client, never a file name.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from urllib.parse import quote_plus

import yaml

REGISTRY_PARAM = "Номер записи в реестре отечественного ПО"
REGISTRY_URL = "https://reestr.digital.gov.ru/reestr/"
IMPORT_MARK = "(Импортозамещение)"
_NONE = {"другое или отсутствует", "не определено", ""}
# Said whenever the flag comes from the vendor table or a category: the feed has a registry number for 0.9 % of offers
# and none for Kaspersky, Dr.Web, МойОфис. «В реестре» is said only with a number.
NO_NUMBER = "номера записи в реестре российского ПО в фиде нет"


@lru_cache(maxsize=1)
def _table() -> dict[str, dict]:
    data = yaml.safe_load((Path(__file__).with_name("russian_vendors.yaml")).read_text(encoding="utf-8"))
    return {v["vendor"]: v for v in data["vendors"]}


def vendor_table() -> dict[str, str]:
    """Map: exact feed vendor string -> display name."""
    return {k: v["name"] for k, v in _table().items()}


def registry_numbers(params: dict[str, list[str]] | None) -> list[str]:
    vals = (params or {}).get(REGISTRY_PARAM, [])
    return [v.strip() for v in vals if v and v.strip().lower() not in _NONE]


def registry_record_url(number: str) -> str:
    return f"{REGISTRY_URL}?PROD_REESTR_NUM={quote_plus(number)}"


def registry_search_url(text: str | None) -> str:
    text = (text or "").strip()
    return f"{REGISTRY_URL}?PROD_NAME={quote_plus(text)}" if text else REGISTRY_URL


def _short_name(name: str) -> str:
    return name.split(" (")[0].strip()


def russian_info(vendor: str, category_path: str | None, params: dict[str, list[str]] | None,
                 product: str | None = None) -> tuple[bool, str | None, str | None]:
    """Return (True, source sentence, URL) when a source confirms Russian origin, else (False, None, None)."""
    nums = registry_numbers(params)
    if nums:
        return True, f"Запись № {nums[0]} в реестре российского ПО", registry_record_url(nums[0])
    row = _table().get((vendor or "").strip())
    query = (row or {}).get("registry_query") or " ".join((product or "").split()[:2])
    if category_path and IMPORT_MARK in category_path:
        leaf = [p for p in category_path.split(" / ") if IMPORT_MARK in p][-1]
        who = _short_name(row["name"]) if row else (vendor or "Производитель")
        return True, (f"{who}: российский вендор, позиция в разделе витрины Softline «{leaf}» "
                      f"({NO_NUMBER})"), registry_search_url(query)
    if row:
        return True, (f"{_short_name(row['name'])} — российский вендор "
                      f"(перечень поставщика; {NO_NUMBER})"), registry_search_url(query)
    return False, None, None


def is_russian(vendor: str, category_path: str | None, params: dict[str, list[str]] | None) -> tuple[bool, str | None]:
    """Return (True, source sentence) when a source confirms Russian origin, else (False, None)."""
    ok, src, _ = russian_info(vendor, category_path, params)
    return ok, src
