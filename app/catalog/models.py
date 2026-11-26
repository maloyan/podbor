"""Return types of the catalog API. All are pydantic models: use .model_dump(mode="json")."""
from __future__ import annotations

from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field


class Category(BaseModel):
    id: int
    path: str
    n_offers: int
    n_priced: int
    n_lines: int


class Offer(BaseModel):
    id: str
    line_id: str
    name: str
    display_name: str
    article: str
    vendor_code: str | None
    vendor: str
    category_id: int
    category_path: str
    url: str
    price: Decimal | None
    available: bool
    band_from: int | None
    band_to: int | None
    band_unit: str | None
    qty_min: int | None
    qty_max: int | None
    price_unit: Literal["per_unit", "per_pack"]
    pack_size: int | None
    edition: str | None
    license_kind: str
    term_months: int | None
    org_type: str | None
    delivery: Literal["electronic", "physical"]
    product_type: Literal["software", "hardware"]
    sales_notes: str | None = None
    description: str | None = None
    params: dict[str, list[str]] = Field(default_factory=dict)
    is_russian: bool = False
    russian_source: str | None = None


class LineHit(BaseModel):
    line_id: str
    title: str
    vendor: str
    category_id: int
    category_path: str
    n_offers: int
    n_priced: int
    n_available: int
    price_min: Decimal | None
    is_russian: bool
    russian_source: str | None
    score: float = 0.0


class LookupHit(BaseModel):
    code: str
    status: Literal["found", "not_found"]
    kind: str | None = None  # article | prefix | wildcard | offer_id | url | slug | name
    offers: list[Offer] = Field(default_factory=list)
    lines: list[LineHit] = Field(default_factory=list)
    n_matched: int = 0


class VariantMatrix(BaseModel):
    line: LineHit
    dimensions: dict[str, list] = Field(default_factory=dict)
    open_slots: list[str] = Field(default_factory=list)
    offers: list[Offer] = Field(default_factory=list)
    n_offers: int
    n_priced: int


class PickResult(BaseModel):
    status: Literal["exact", "ambiguous", "no_match", "no_price"]
    offer: Offer | None = None
    quantity: int | None = None
    unit_price: Decimal | None = None
    total: Decimal | None = None
    explain: str = ""
    open_slots: list[str] = Field(default_factory=list)
    nearest: dict[str, list] = Field(default_factory=dict)


class NeedHit(BaseModel):
    need_id: str
    title: str
    category_ids: list[int]
    categories: list[str]
    questions: list[str]
    score: float
