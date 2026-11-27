"""Products that the feed does not sell, mapped to their software class (outside.yaml). No model.

Catalog.outside_class(text) uses it: for «нужен Tableau» it returns the catalog's priced lines of the class «BI и
аналитика данных», Russian vendors first, marked «не аналог, а продукты того же класса».
"""
from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

import yaml

NOTE = "не аналог, а продукты того же класса"


@lru_cache(maxsize=1)
def load_outside() -> dict:
    return yaml.safe_load(Path(__file__).with_name("outside.yaml").read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def _class_rx() -> dict[str, re.Pattern]:
    return {k: re.compile(v["title_rx"], re.I) for k, v in load_outside()["classes"].items()}


def class_rx(class_id: str) -> re.Pattern:
    return _class_rx()[class_id]


@lru_cache(maxsize=None)
def cat_rx(class_id: str) -> re.Pattern | None:
    """Regex on the category path of a class-mate line (optional key cat_rx)."""
    v = load_outside()["classes"][class_id].get("cat_rx")
    return re.compile(v, re.I) if v else None


@lru_cache(maxsize=None)
def exclude_rx(class_id: str) -> re.Pattern | None:
    """Regex on «title + category path» of lines that are never class-mates (optional key exclude_rx)."""
    v = load_outside()["classes"][class_id].get("exclude_rx")
    return re.compile(v, re.I) if v else None


def find_product(text: str) -> tuple[dict, str] | None:
    """The outside product named in the text and the matched form (whole words, longest form first)."""
    low = " " + re.sub(r"[^\w.+/&-]+", " ", (text or "").lower().replace("ё", "е")) + " "
    best = None
    for p in load_outside()["products"]:
        for f in p["forms"]:
            f2 = f.lower().replace("ё", "е")
            if re.search(r"(?<![\w])" + re.escape(f2) + r"(?![\w])", low) and (best is None or len(f2) > len(best[1])):
                best = (p, f2)
    return best
