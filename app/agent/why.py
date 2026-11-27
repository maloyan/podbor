"""Truth-tested phrases of the card reason line (wave 12, juror round R04b item 2).

Each phrase that code writes under a card is true by catalog data, or it is not written:
- «пакет ровно на N <unit>»: the offer is a real pack (price_unit = per_pack) and the pick covers exactly the client's
  number. A per-unit licence (Office H&B 2024 «на 1 ПК» × 5, КриптоПро CSP «на одном рабочем месте» × 3) never gets it.
- «пакет на N <unit>, с запасом»: a real pack that covers more than the client's number.
- «на X ₽ дешевле другого варианта»: this card's total is STRICTLY lower than every other card's total; X is the
  difference to the next cheapest card, by code. Equal totals get no «дешевле».
- the unit word comes from the offer's own name («50 ПК»), never from a guessed band unit («50 пользователей»).
"""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Any

_UNIT_IN_NAME = re.compile(
    r"(?:на |для |, |\()(\d+)\s*(пк|пользовател\w*|узл\w*|рабоч\w* мест\w*|рабоч\w* станц\w*|компьютер\w*|"
    r"устройств\w*|почтов\w* ящик\w*|users?|mailbox\w*|workstations?|devices?|хост\w*|сервер\w*)",
    re.I,
)


def _get(o: Any, key: str) -> Any:
    if isinstance(o, dict):
        return o.get(key)
    return getattr(o, key, None)


def _dec(x: Any) -> Decimal | None:
    if x in (None, ""):
        return None
    try:
        return Decimal(str(x).replace(" ", "").replace(" ", "").replace(",", "."))
    except (InvalidOperation, ValueError):
        return None


def money(x: Decimal) -> str:
    v = x.quantize(Decimal("0.01"))
    whole, frac = f"{v:.2f}".split(".")
    whole = f"{int(whole):,}".replace(",", " ")
    return f"{whole} ₽" if frac == "00" else f"{whole},{frac} ₽"


def unit_word(offer: Any, n: int) -> str | None:
    """The unit as the offer's own name writes it next to the number n: «ПК» of «на 50 ПК», «пользователей» of
    «, 50 пользователей». None when the name has no such pair."""
    name = str(_get(offer, "display_name") or _get(offer, "name") or "")
    for m in _UNIT_IN_NAME.finditer(name):
        if int(m.group(1)) == int(n):
            w = m.group(2)
            return "ПК" if w.lower() == "пк" else w
    return None


def pack_phrase(offer: Any, pick: dict) -> str | None:
    """«пакет ровно на N …» / «пакет на N …, с запасом» for a real pack only; None for a per-unit licence."""
    if _get(offer, "price_unit") != "per_pack":
        return None
    try:
        cov = int(pick.get("covers")) if pick.get("covers") not in (None, "") else None
    except (TypeError, ValueError):
        cov = None
    if not cov:
        return None
    unit = unit_word(offer, cov)
    what = f"{cov} {unit}" if unit else str(cov)
    how = pick.get("coverage")
    if how == "reserve":
        return f"пакет на {what}, с запасом"
    if how == "exact":
        return f"пакет ровно на {what}"
    return None


def cheaper_phrase(offer_id: str, cards: list[dict]) -> str | None:
    """«на X ₽ дешевле другого варианта» only for the one card whose total is strictly the lowest."""
    totals = [(t, str(c.get("offer_id"))) for c in cards if (t := _dec(c.get("total"))) is not None]
    if len(totals) < 2:
        return None
    mine = next((t for t, oid in totals if oid == str(offer_id)), None)
    if mine is None:
        return None
    others = sorted(t for t, oid in totals if oid != str(offer_id))
    if not others or not mine < others[0]:
        return None
    diff = others[0] - mine
    return f"на {money(diff)} дешевле {'другого варианта' if len(totals) == 2 else 'остальных вариантов'}"
