"""answer_snippets: the page paragraphs most related to a question.

Simple word overlap with Russian prefix matching: each word is cut to its first 5 letters
(«лицензируется» and «лицензия» both give «лицен»). No model, no index; one page has at
most a few hundred paragraphs.
"""
from __future__ import annotations

import math
import re
from typing import TYPE_CHECKING

from app.pages.models import Snippet, _paragraphs

if TYPE_CHECKING:
    from app.pages.models import ProductPage

STOP = {
    "и", "в", "во", "на", "с", "со", "по", "для", "от", "до", "из", "к", "ко", "о", "об", "у", "за",
    "не", "ли", "а", "но", "или", "что", "как", "это", "то", "же", "бы", "мы", "вы", "я", "он",
    "она", "они", "его", "ее", "их", "есть", "ваш", "наш", "можно", "нужно", "какой", "какие",
    "какая", "сколько", "ли", "при", "под", "the", "a", "of", "to", "and", "is",
}
PREFIX = 5
# A question word maps to the words the page uses for the same thing.
SYNONYMS = {
    "ждать": ["срок", "достав"], "ключ": ["достав", "электр"], "физли": ["физли", "юрлиц", "юриди", "конеч"],
    "юрлиц": ["юриди", "юрлиц", "конеч"], "требо": ["систе", "требо", "операц"], "налич": ["налич", "срок"],
    "пользо": ["пользо", "лицен"], "устро": ["устро", "узлов", "лицен"], "компь": ["пк", "устро", "узлов"],
    "аналог": ["росси", "отече", "реест"],
}


def stems(text: str) -> set[str]:
    words = re.findall(r"[a-zа-яё0-9]+", text.lower().replace("ё", "е"))
    return {w[:PREFIX] for w in words if w not in STOP and (len(w) > 1 or w.isdigit())}


def _query_stems(q: str) -> set[str]:
    base = stems(q)
    extra = set()
    for s in base:
        for key, alts in SYNONYMS.items():
            if s.startswith(key[:PREFIX]) or key.startswith(s):
                extra.update(a[:PREFIX] for a in alts)
    return base | extra


def _sections(page: "ProductPage") -> list[tuple[str, str, str]]:
    out: list[tuple[str, str, str]] = []

    def paras(section: str, text: str | None, url: str | None = None):
        if not text:
            return
        for p in _paragraphs(text):
            if len(p) > 15:
                out.append((section, p, url or page.url))

    if page.request_price:
        out.append(("Цена", "Запросить цену. " + (page.request_price_text or ""), page.url))
    elif page.price is not None:
        out.append(("Цена", f"Цена: {page.price} {page.price_unit_text or ''}".strip(), page.url))
    paras("Доставка", page.delivery_text)
    paras("Кому доступно", page.buyer_text)
    paras("Правила лицензирования", page.licensing_rules, page.licensing_url)
    paras("Системные требования", page.system_requirements)
    paras("Описание", page.description)
    for k, v in (page.specs or {}).items():
        out.append(("Характеристики", f"{k}: {v}", page.url))
    for row in page.versions_compare or []:
        out.append(("Сравнение версий", " | ".join(c for c in row if c), page.url))
    for qa in page.faq or []:
        out.append(("Вопросы", f"{qa['q']} {qa['a']}", page.url))
    return out


def rank_snippets(page: "ProductPage", question: str, k: int = 3) -> list[Snippet]:
    q = _query_stems(question)
    if not q:
        return []
    scored = []
    for i, (section, text, url) in enumerate(_sections(page)):
        s = stems(text) | stems(section)
        hit = len(q & s)
        if not hit:
            continue
        # Soft length penalty; the FAQ block is shared by many products of a vendor, so it
        # counts less than the product's own sections.
        score = hit / (len(s) + 4) ** 0.3 * (0.7 if section == "Вопросы" else 1.0)
        scored.append((score, i, section, text, url))
    scored.sort(key=lambda t: (-t[0], t[1]))
    return [Snippet(section=sec, text=txt[:600], score=round(sc, 3), url=url)
            for sc, _, sec, txt, url in scored[:k]]
