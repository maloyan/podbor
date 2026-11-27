"""Client need -> feed categories, through needs.yaml. No model."""
from __future__ import annotations

import re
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


# Russian inflection endings: a need stem matches a word only when the rest of the word is one of them
# («почт» = почту, почтой; «карт» = карты, but not карточке or картридж; «дом» = дома, but not домен).
_ENDINGS = set("""а я о е ы и у ю ь й ой ей ий ый ая яя ое ее ые ие ую юю ом ем ам ям ах ях ов ев ми ами ями ого его ому
ему ым ыми ими ых их ия ию ии ием иям иях иями ть ить ать ять еть ут ют ит ат ят ите ил ила или ный ная ное ные ного ной
ному ным ных ную ными ний ние ния нию нием ниями ниях""".split())
_LATIN_ENDINGS = {"", "s", "es"}


def word_hit(stem: str, tok: str) -> bool:
    """tok is the stem itself or the stem + an inflection ending (whole word, never a substring of another word)."""
    if tok == stem:
        return True
    if not tok.startswith(stem):
        return False
    tail = tok[len(stem):]
    if re.search(r"[a-z0-9]", stem):
        return tail in _LATIN_ENDINGS
    return tail in _ENDINGS


def _word_hits(word: str, toks: list[str]) -> bool:
    """A need word or phrase in the client's tokens: every part a whole word with its inflections, in order."""
    parts = word.lower().replace("ё", "е").split()
    i = 0
    for t in toks:
        if i < len(parts) and word_hit(parts[i], t):
            i += 1
    return i == len(parts)


_COUNTED_CONN_RE = re.compile(r"\d+\s+(?:одновременн\w+\s+)?(?:подключени\w*|рабоч\w+\s+мест\w*|мест\w*\b)",
                              re.IGNORECASE)


def score_need(need: dict, text: str) -> float:
    # wave 14 (R05): «на 35 подключений» counts a licence unit, it is no word of the need «удалённый доступ»
    text = _COUNTED_CONN_RE.sub(" ", text or "")
    toks = [t.replace("ё", "е") for t in tokens(text)]
    score = float(sum(1 for w in need.get("words", []) if _word_hits(w, toks)))
    # wave 21: a phrase that names the need by itself («подключались к своим рабочим компьютерам») outweighs the
    # generic words of another need («рабочим», «компьютерам», «сотрудники» of the antivirus need)
    pat = need.get("strong_re")
    if pat and re.search(pat, (text or "").replace("ё", "е"), re.IGNORECASE):
        score += 5.0
    # wave 21 (R07 D4): a need the client refuses («антивирус не нужен») is out of the match
    refused = [m.group(1).lower().replace("ё", "е") for m in _REFUSED_RE.finditer(text or "")]
    if refused and any(_word_hits(w, refused) for w in need.get("words", [])):
        return 0.0
    return score


_NOT_VENDOR_WORDS = {"нет", "net", "да", "так", "все", "всё", "вот", "как", "это"}
_REFUSED_RE = re.compile(r"([а-яёa-z]{3,})\s+(?:нам\s+|мне\s+)?не\s+(?:нуж\w*|надо|требу\w*|интересу\w*)",
                         re.IGNORECASE)


def _anchor(text: str, cat: "Catalog") -> tuple[str, dict[int, int]] | None:
    """The vendor or product line the text names, and its categories with the number of its lines in each.
    Vendor first (vendor_known: «Р7-Офис», «Касперский», «Dr.Web»); else the best line of search_lines whose first
    product word (not the brand, not a need word) is a whole word of the text («Компас», «MDaemon»)."""
    from collections import Counter

    con = cat._con()
    v = cat.vendor_known(text)
    if v is not None and str(getattr(v, "matched", "") or "").lower() in _NOT_VENDOR_WORDS:
        v = None  # wave 21: «Нет, антивирус не нужен» is no vendor «Net Software»
    if v is not None:
        rows = con.execute("SELECT lc.category_id, count(*) FROM lines l JOIN line_categories lc ON lc.line_id=l.line_id "
                           "WHERE l.vendor=? AND l.n_priced>0 GROUP BY lc.category_id", (v.vendor,)).fetchall()
        if not rows:
            rows = con.execute("SELECT lc.category_id, count(*) FROM lines l JOIN line_categories lc ON lc.line_id=l.line_id "
                               "WHERE l.vendor=? GROUP BY lc.category_id", (v.vendor,)).fetchall()
        if rows:
            return v.vendor, dict(rows)
    toks = [t.replace("ё", "е") for t in tokens(text)]
    need_words = [w for n in load_needs() for w in n.get("words", [])]
    try:
        hits = cat.search_lines(text, limit=3)
    except Exception:  # noqa: BLE001 - a search error must not stop the need map
        hits = []
    from .names import vendor_brand

    for h in hits[:1]:
        brand = set(tokens(vendor_brand(h.vendor)))
        core = [t for t in tokens(h.title) if t not in brand and len(t) >= 4 and not t.isdigit()]
        if core and core[0] in toks and not any(_word_hits(w, [core[0]]) for w in need_words):
            cats = Counter(r[0] for r in con.execute("SELECT category_id FROM line_categories WHERE line_id=?", (h.line_id,)))
            if cats:
                return h.title, dict(cats)
    return None


def match_needs(text: str, cat: "Catalog", limit: int = 5) -> list[NeedHit]:
    """Needs found in the text, best first, with the categories that hold offers (priced first).
    Order of evidence: 1) a vendor or product line named in the text: only needs whose categories hold that vendor's
    (line's) lines, ranked by the need words, then by how many of the vendor's lines the need's categories hold; when no
    need holds them, one hit for the vendor's own categories (need_id «vendor:<name>»); 2) else need words, each a whole
    word with its inflections («карточке» is not «карты»)."""
    info = {c.id: c for c in cat.categories()}
    anchor = _anchor(text, cat)
    if anchor is not None:
        name, vcats = anchor
        scored = []
        for n in load_needs():
            own = set(n["category_ids"])
            weight = sum(k for c, k in vcats.items() if c in own)
            if not weight:
                continue
            jac = len(own & set(vcats)) / len(own | set(vcats))
            scored.append((score_need(n, text), weight, jac, n))
        scored.sort(key=lambda x: (-x[0], -x[1], -x[2]))
        out = []
        for s, w, j, n in scored[:limit]:
            ids = [c for c in n["category_ids"] if c in info]
            ids.sort(key=lambda c: (c not in vcats, info[c].n_priced == 0, -info[c].n_priced))
            if ids:
                out.append(NeedHit(need_id=n["id"], title=n["title"], category_ids=ids,
                                   categories=[info[c].path for c in ids], questions=n.get("questions", []),
                                   score=10.0 + s))
        if out:
            return out
        ids = sorted((c for c in vcats if c in info), key=lambda c: (-vcats[c], -info[c].n_priced))
        if ids:
            leaf = info[ids[0]].path.split(" / ")[-1]
            return [NeedHit(need_id=f"vendor:{name}", title=leaf, category_ids=ids[:4],
                            categories=[info[c].path for c in ids[:4]], questions=[], score=10.0)]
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
    if out and out[0].score >= 5:  # wave 21: a strong phrase decides; weaker generic-word needs are dropped
        out = [h for h in out if h.score > out[0].score - 4]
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
