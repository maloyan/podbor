"""Client need -> feed categories, through needs.yaml. No model."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

import yaml

from .models import NeedHit
from .search import tokens

if TYPE_CHECKING:
    from .store import Catalog


@lru_cache(maxsize=1)
def load_needs() -> list[dict]:
    data = yaml.safe_load(Path(__file__).with_name("needs.yaml").read_text(encoding="utf-8"))
    return data["needs"]


def _hits(word: str, toks: list[str], text: str) -> bool:
    w = word.lower().replace("ё", "е")
    if " " in w:
        parts = w.split()
        # every part must start some token, in order
        i = 0
        for t in toks:
            if i < len(parts) and t.startswith(parts[i]):
                i += 1
        return i == len(parts)
    if len(w) < 3:
        return w in toks
    return any(t.startswith(w) for t in toks)


def score_need(need: dict, text: str) -> float:
    toks = tokens(text)
    low = " ".join(toks)
    return float(sum(1 for w in need.get("words", []) if _hits(w, toks, low)))


def match_needs(text: str, cat: "Catalog", limit: int = 5) -> list[NeedHit]:
    """Needs found in the text, best first, with the categories that hold offers (priced first)."""
    info = {c.id: c for c in cat.categories()}
    out: list[NeedHit] = []
    for n in load_needs():
        s = score_need(n, text)
        if s <= 0:
            continue
        ids = [c for c in n["category_ids"] if c in info]
        ids.sort(key=lambda c: (info[c].n_priced == 0, -info[c].n_priced))
        if not ids:
            continue
        out.append(NeedHit(need_id=n["id"], title=n["title"], category_ids=ids,
                           categories=[info[c].path for c in ids], questions=n.get("questions", []), score=s))
    out.sort(key=lambda h: -h.score)
    return out[:limit]


def related_categories(cat_ids: list[int]) -> list[int]:
    """Categories of every need that holds one of cat_ids."""
    out: list[int] = []
    for n in load_needs():
        if set(n["category_ids"]) & set(cat_ids):
            out.extend(c for c in n["category_ids"] if c not in out)
    return out


def need_keywords(cat_ids: list[int]) -> list[str]:
    """Line keywords of the needs that hold one of cat_ids (for analog ranking)."""
    out: list[str] = []
    for n in load_needs():
        if set(n["category_ids"]) & set(cat_ids):
            out.extend(k for k in n.get("keywords", []) if k not in out)
    return out
