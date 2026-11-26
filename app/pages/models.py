"""Return types of the product page reader. Pydantic models: use .model_dump(mode="json")."""
from __future__ import annotations

import re
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel

FactKind = Literal["delivery", "buyer", "licensing", "requirements", "quantity", "price", "description"]


class Fact(BaseModel):
    kind: FactKind
    text: str  # the page's own words, max 400 characters
    url: str  # the page the text comes from (offer page or product family page)
    fetched_at: str  # ISO 8601 UTC


class Snippet(BaseModel):
    section: str
    text: str
    score: float
    url: str


class ProductPage(BaseModel):
    url: str
    title: str | None = None
    price: Decimal | None = None  # price per unit as the page shows it («7 703,10 ₽/шт»)
    currency: str | None = None  # JSON-LD priceCurrency, «RUB»
    price_unit_text: str | None = None  # «₽/шт»
    price_total_text: str | None = None  # the large price = total at the minimum quantity, «77 031 ₽»
    quantity_min: int | None = None  # JSON-LD offers.eligibleQuantity.minValue
    quantity_max: int | None = None
    quantity_bands: list[dict] | None = None  # [{min, max, url, can_buy}] from the quantity counter
    request_price: bool = False  # the page shows «Запросить цену» in place of a price
    request_price_text: str | None = None
    availability: str | None = None  # JSON-LD offers.availability, «InStock»
    delivery_text: str | None = None
    buyer_text: str | None = None  # «Доступно только юридическим лицам и ИП ...»
    licensing_rules: str | None = None  # tab «Схемы лицензирования» of the product family page
    licensing_url: str | None = None  # the family page that holds licensing_rules
    system_requirements: str | None = None
    description: str | None = None
    versions_compare: list[list[str]] | None = None
    specs: dict[str, str] | None = None
    faq: list[dict] | None = None  # [{q, a}] from the JSON-LD FAQPage
    vendor: str | None = None
    article: str | None = None
    breadcrumbs: list[str] | None = None
    family_url: str | None = None
    fetched_at: str | None = None
    http_status: int | None = None
    stale: bool = False  # True when a failed fetch returned an older cached copy

    # ------------------------------------------------------------------
    def facts(self) -> list[Fact]:
        """Short sourced facts for the agent. Text is the page's own words, cut at 400 characters."""
        at = self.fetched_at or ""
        out: list[Fact] = []

        def add(kind: FactKind, text: str | None, url: str | None = None):
            if text:
                out.append(Fact(kind=kind, text=_cut(text, 400), url=url or self.url, fetched_at=at))

        if self.request_price:
            add("price", "Запросить цену. " + (self.request_price_text or ""))
        elif self.price is not None:
            shown = _fmt_price(self.price) + (" " + self.price_unit_text if self.price_unit_text else "")
            if self.price_total_text and self.quantity_min and self.quantity_min > 1:
                shown += f"; от {self.quantity_min} шт: {self.price_total_text}"
            add("price", shown)
        if self.quantity_min is not None:
            q = next((f"{k}: {v}" for k, v in (self.specs or {}).items()
                      if re.match(r"(?i)(к-во|количество|кол-во)", k)), None)
            add("quantity", q or f"Количество в этой позиции: от {self.quantity_min} до {self.quantity_max}")
        add("delivery", self.delivery_text)
        add("buyer", self.buyer_text)
        for k in ("Конечный пользователь", "Тип клиента", "Пользователь"):
            if self.specs and k in self.specs:
                add("buyer", f"{k}: {self.specs[k]}")
                break
        if self.licensing_rules:
            paras = [p for p in _paragraphs(self.licensing_rules) if not p.startswith("|")]
            for para in paras[:2]:
                add("licensing", para, self.licensing_url)
        add("requirements", self.system_requirements)
        if self.description:
            add("description", _paragraphs(self.description)[0])
        return out

    def answer_snippets(self, question: str, k: int = 3) -> list[Snippet]:
        from app.pages.snippets import rank_snippets

        return rank_snippets(self, question, k)


def _paragraphs(text: str) -> list[str]:
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    # Glue a short heading to the paragraph after it.
    out: list[str] = []
    for p in paras:
        if out and len(out[-1]) < 60 and "\n" not in out[-1] and not out[-1].endswith("."):
            out[-1] = out[-1] + (" " if out[-1].endswith(":") else ". ") + p
        else:
            out.append(p)
    return out or [text]


def _cut(text: str, n: int) -> str:
    text = re.sub(r"[ \t]+", " ", text).strip()
    if len(text) <= n:
        return text
    head = text[:n]
    cut = max(head.rfind(". "), head.rfind(".\n"), head.rfind("\n"))
    if cut >= n * 0.5:
        return head[: cut + 1].strip()
    return head[: head.rfind(" ")].rstrip(",;:") + " …"


def _fmt_price(p: Decimal) -> str:
    q = p.quantize(Decimal("0.01"))
    whole, _, frac = f"{q:.2f}".partition(".")
    whole = f"{int(whole):,}".replace(",", " ")
    return whole if frac == "00" else f"{whole},{frac}"

