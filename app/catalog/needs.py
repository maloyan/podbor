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
def _data() -> dict:
    return yaml.safe_load(Path(__file__).with_name("needs.yaml").read_text(encoding="utf-8"))


def load_needs() -> list[dict]:
    return _data()["needs"]


def hint_stems(words: list[str]) -> list[list[str]]:
    """Each client hint («Exchange», «файловые серверы») -> the title stems it points to (one group per hint).
    A hint with no entry in hint_words stands for itself."""
    table = _data().get("hint_words") or {}
    out: list[list[str]] = []
    for w in words:
        toks = tokens(w)
        if not toks:
            continue
        group: list[str] = []
        for key, stems in table.items():
            if _hits(key, toks, " ".join(toks)):
                group.extend(s.lower() for s in stems)
        out.append(list(dict.fromkeys(group or [t[:6] for t in toks if len(t) >= 3])))
    return [g for g in out if g]


def needs_for(category_ids: list[int], text: str | None = None, need_id: str | None = None) -> list[dict]:
    """Needs behind a need_variants call, best first: the named need; else needs whose categories overlap the given
    ones, ranked by the client's words (score_need), then by how exactly the category sets match."""
    needs = load_needs()
    if need_id:
        return [n for n in needs if n["id"] == need_id]
    cats = set(category_ids)
    scored = []
    for n in needs:
        own = set(n["category_ids"])
        if not own & cats:
            continue
        jac = len(own & cats) / len(own | cats)
        scored.append((score_need(n, text) if text else 0.0, jac, n))
    scored.sort(key=lambda x: (-x[0], -x[1]))
    if text and scored and scored[0][0] > 0:
        return [n for s, _, n in scored if s > 0][:3]
    return [n for _, _, n in scored[:1]]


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


def cover_keys(must_cover: list[str]) -> list[tuple[str, str]]:
    """Client needs (need ids or words: «почта», «файлы», «файловые серверы», «рабочие станции») -> (key, the client's
    word). A word with no entry stays its own key and is covered only by a title that holds it."""
    table = _data().get("cover_keys") or {}
    out: list[tuple[str, str]] = []
    for w in must_cover:
        low = w.lower().replace("ё", "е").strip()
        toks = tokens(low) or [low]
        key = next((k for k, v in table.items() if low in v.get("words", []) or any(_hits(x, toks, low) for x in v.get("words", []))), None)
        key = key or low
        if key not in [k for k, _ in out]:
            out.append((key, w))
    return out


def covers(key: str, title: str) -> bool:
    table = _data().get("cover_keys") or {}
    t = title.lower().replace("ё", "е")
    pats = table.get(key, {}).get("title") or [key]
    return any(p in t for p in pats)


def cover_need_ids(keys: list[str]) -> list[str]:
    table = _data().get("cover_needs") or {}
    return list(dict.fromkeys(table[k] for k in keys if k in table))


def text_cover(text: str | None) -> list[str]:
    """Need words of the cover table that the client's text names («защитить почту и файлы» -> почта, файлы)."""
    table = _data().get("cover_keys") or {}
    toks = tokens(text or "")
    low = " ".join(toks)
    names = {"mail": "почта", "files": "файлы", "workstations": "рабочие станции"}
    return [names.get(k, k) for k, v in table.items() if any(_hits(w, toks, low) for w in v.get("words", []) if len(w) >= 4)]
