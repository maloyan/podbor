"""Return types of the catalog API. All are pydantic models: use .model_dump(mode="json")."""
from __future__ import annotations

from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, computed_field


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
    available: bool  # the feed's raw «available» attribute (same value as feed_available); use in_stock for stock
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
    russian_url: str | None = None
    buyer: Literal["legal", "private", "any"] | None = None
    buyer_note: str | None = None
    support_level: str | None = None
    support_months: int | None = None
    purpose: str | None = None
    arch: str | None = None
    family_id: str | None = None
    # OS platforms (names.platforms): description «Платформа:», platform param, name words; [] = unknown
    platforms: list[str] = Field(default_factory=list)

    @computed_field
    @property
    def platform_unknown(self) -> bool:
        """The feed gives no platform for this offer: the agent asks the client to confirm the platform."""
        return not self.platforms

    @computed_field
    @property
    def in_stock(self) -> bool:
        """«Все товары, где есть цена, считаются в наличии» (the shop owner, kick-off 2026-11-26): price > 0."""
        return self.price is not None and self.price > 0

    @computed_field
    @property
    def feed_available(self) -> bool:
        """The feed's raw «available» attribute. 11,170 priced offers have it false: they are still in stock."""
        return self.available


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
    russian_url: str | None = None
    family_id: str | None = None
    score: float = 0.0
    # search_lines(quantity=N): can a priced offer of the line buy N seats with no minimum raise,
    # and the total for N when one exact default pick (new, 12 months, commercial) exists.
    fits_quantity: bool | None = None
    price_for_quantity: Decimal | None = None
    offer_for_quantity: str | None = None
    # the query words matched only offer names of this line (not its title): those offers and their licence kinds
    matched_offer_ids: list[str] = Field(default_factory=list)
    matched_license_kinds: list[str] = Field(default_factory=list)
    note: str | None = None
    # Catalog.similar: one line on why this line is close («та же линейка, другая редакция», …)
    why: str | None = None
    # priced offers a NEW buyer can buy (new licence, subscription, key; not renewal, upgrade, support, legalization,
    # academic, government or NGO). A line with n_priced > 0 and n_priced_new = 0 sells only renewals or support.
    n_priced_new: int = 0
    # «Номер записи в реестре отечественного ПО» of any offer of the line, else None
    russian_registry_no: str | None = None
    # union of the platforms of the line's offers (names.platforms); platform_unknown = no offer names one
    platforms: list[str] = Field(default_factory=list)
    platform_unknown: bool = True

    @computed_field
    @property
    def in_stock(self) -> bool:
        """The line has at least one priced offer (price presence = in stock)."""
        return self.n_priced > 0


class LookupHit(BaseModel):
    code: str
    status: Literal["found", "not_found"]
    kind: str | None = None  # article | prefix | wildcard | offer_id | url | slug | name
    fuzzy: bool = False  # True when the code matched only after a typo fix (one wrong, missing or extra character)
    matched_code: str | None = None  # the feed article that a fuzzy hit matched
    offers: list[Offer] = Field(default_factory=list)
    lines: list[LineHit] = Field(default_factory=list)
    n_matched: int = 0
    line: LineHit | None = None  # line of the first offer
    price_status: Literal["priced", "no_price", "mixed"] | None = None  # over the returned offers
    # how a shop URL resolved: offer_id_in_url | article_in_slug | slug_words | vendor_page (None for other codes)
    method: str | None = None


class VariantMatrix(BaseModel):
    line: LineHit
    dimensions: dict[str, list] = Field(default_factory=dict)
    open_slots: list[str] = Field(default_factory=list)
    offers: list[Offer] = Field(default_factory=list)
    n_offers: int
    n_priced: int
    status: Literal["ok", "no_match"] = "ok"  # no_match: a slot value does not exist; nearest holds the real values
    nearest: dict[str, list] = Field(default_factory=dict)
    lines_used: list[str] = Field(default_factory=list)  # line ids whose offers are in this matrix (family siblings)
    explain: str = ""


class PickResult(BaseModel):
    """One priced choice. quantity = number of cart units (шт.) to buy; covers = seats that buy covers."""
    status: Literal["exact", "ambiguous", "no_match", "no_price", "quantity_out_of_band"]
    offer: Offer | None = None
    line_id: str | None = None  # line that holds the offer (can be a sibling line of the family)
    quantity: int | None = None
    covers: int | None = None
    unit_price: Decimal | None = None
    total: Decimal | None = None
    price_unit: Literal["per_unit", "per_pack"] | None = None
    explain: str = ""
    open_slots: list[str] = Field(default_factory=list)
    nearest: dict[str, list] = Field(default_factory=dict)
    split_slot: str | None = None  # ambiguous: the ONE dimension to ask next
    split_values: list = Field(default_factory=list)  # its values in client words (<= 6)
    candidates: list["PickResult"] = Field(default_factory=list)  # ambiguous: up to 4 priced options
    # slots that the catalog filled because the client did not name them (license_kind=new, org_type=commercial)
    defaults_applied: dict[str, str] = Field(default_factory=dict)
    # need_variants(must_cover=[...]): which of the client's needs this variant covers by its own name or params
    covers_needs: list[str] = Field(default_factory=list)
    missing_needs: list[str] = Field(default_factory=list)

    @computed_field
    @property
    def in_stock(self) -> bool:
        """The picked offer has a price (price presence = in stock)."""
        return self.offer is not None and self.offer.in_stock


class VendorHit(BaseModel):
    """Catalog.vendor_known: a vendor named in the client's text that exists in the feed."""
    vendor: str
    matched: str  # the word of the text that named it
    n_offers: int
    n_priced: int
    n_lines: int


class NeedHit(BaseModel):
    need_id: str
    title: str
    category_ids: list[int]
    categories: list[str]
    questions: list[str]
    score: float
