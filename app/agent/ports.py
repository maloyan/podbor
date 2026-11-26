"""Thin interfaces of the modules that the agent calls (SPEC sections 4 and 7).

The agent never depends on the concrete classes. Results may be dataclasses,
pydantic models or dicts: `as_dict` turns any of them into a plain dict.
"""
from __future__ import annotations

import dataclasses
from decimal import Decimal
from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class CatalogPort(Protocol):
    def categories(self) -> list[Any]: ...
    def search_lines(self, query: str | None = None, *, category_ids: list[int] | None = None,
                     vendor: str | None = None, russian_only: bool = False,
                     product_type: str | None = None, priced_only: bool = False,
                     limit: int = 8) -> list[Any]: ...
    def lookup(self, codes: list[str]) -> list[Any]: ...
    def line_variants(self, line_id: str, **slots: Any) -> Any: ...
    def pick_offer(self, line_id: str, *, quantity: int | None = None, **slots: Any) -> Any: ...
    def get_offer(self, offer_id: str) -> Any | None: ...
    def analogs(self, line_id: str, *, russian_only: bool = False, limit: int = 5) -> list[Any]: ...
    def need_categories(self, text: str) -> list[Any]: ...


@runtime_checkable
class KBPort(Protocol):
    def search(self, query: str, k: int = 3) -> list[Any]: ...


class KPBuilder(Protocol):
    def __call__(self, items: list[dict], client_name: str | None, payment_terms: str | None,
                 delivery_term: str | None, valid_until: str | None) -> str: ...


def as_dict(obj: Any) -> Any:
    """Convert dataclasses, pydantic models, objects and containers to plain JSON-able data."""
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    if isinstance(obj, Decimal):
        return format(obj.normalize(), "f") if obj == obj.to_integral() else format(obj, "f")
    if isinstance(obj, dict):
        return {str(k): as_dict(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set, frozenset)):
        return [as_dict(v) for v in obj]
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: as_dict(getattr(obj, f.name)) for f in dataclasses.fields(obj)}
    if hasattr(obj, "model_dump"):
        return as_dict(obj.model_dump())
    if hasattr(obj, "_asdict"):
        return as_dict(obj._asdict())
    if hasattr(obj, "__dict__"):
        return {k: as_dict(v) for k, v in vars(obj).items() if not k.startswith("_")}
    return str(obj)
