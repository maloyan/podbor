"""Wave 11, item 4: products sold as a base + clients. A small dependency table by vendor family. No model.

The juror round R04 (record 101604): the client asked for 5 client licences of a 1С configuration and said he has no
1С yet. The agent showed only the client licences (66 700 ₽), never the base supply (49 600 ₽), and asked back «Вам
нужна платформа?». Rules:
- a dependent part (a 1С client licence, a MDaemon add-on) + the client says he lacks the base → ONE variant with two
  rows (the base supply and the dependent part) and the summed total;
- a rule with no base offer in the catalog (Termidesk connections → the server part, the load balancer) → one line,
  the manager confirms the server configuration;
- free consoles that come with the product (Kaspersky Security Center with KES; Dr.Web «Центр управления» when the
  bundle name says it) → one line, nothing to buy;
- no rule → «состав уточнит менеджер».
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable

from app.agent.ports import as_dict

NO_BASE_RE = re.compile(
    r"(?:1\s?с|платформ\w*|основн\w+\s+поставк\w*|сервер\w*|mdaemon|базов\w+\s+лиценз\w*)\s+(?:у\s+нас\s+)?"
    r"(?:ещ[её]\s+|пока\s+|вообще\s+|совсем\s+)?нет|нет\s+(?:у\s+нас\s+)?(?:ещ[её]\s+|пока\s+)?(?:1\s?с|платформ|сервер|"
    r"основн\w+\s+поставк|базов)|с\s+нуля|впервые|первый\s+раз\s+(?:покупа|бер[её]м)|ничего\s+(?:ещ[её]\s+)?нет|"
    r"не\s+(?:было|стоит|установлен\w*)\s+(?:1\s?с|платформ)", re.IGNORECASE)
BASE_Q_RE = re.compile(r"платформ\w*|основн\w+\s+поставк\w*|базов\w+\s+(?:лиценз|поставк)\w*|1С\s+уже\s+(?:есть|стоит)|"
                       r"уже\s+есть\s+1С|есть\s+ли\s+у\s+вас\s+(?:1С|сервер)", re.IGNORECASE)


def _g(d: Any, k: str, default: Any = None) -> Any:
    d = as_dict(d) or {}
    v = d.get(k)
    return default if v is None else v


def _name(o: Any) -> str:
    return str(_g(o, "display_name") or _g(o, "name") or "")


@dataclass
class Dep:
    rule: str
    base_id: str | None = None   # a priced base offer to add as the first row
    line: str | None = None      # the line for the client


ONE_C_CLIENT_RE = re.compile(r"\b1\s?С\b.*клиентск\w*\s+лиценз|клиентск\w*\s+лиценз\w*.*\b1\s?С\b", re.IGNORECASE)
MDAEMON_ADDON_RE = re.compile(r"mdaemon.*(?:activesync|antivirus|anti-?spam|connector|security\s*plus|webmail|"
                              r"outlook)", re.IGNORECASE)
TERMIDESK_CONN_RE = re.compile(r"(?:термидеск|termidesk).*диспетчер\w*\s+подключени", re.IGNORECASE)


def one_c_key(name: str) -> str | None:
    """The configuration words of a 1С client licence name: «ITOB 1С: Управление автотранспортом Стандарт (клиентская
    лицензия), на 5 рабочих мест» → «Управление автотранспортом Стандарт»."""
    m = re.search(r"1\s?С\s*:\s*(?:Предприятие\s*8[.,]?\s*)?([^(,]+?)\s*(?:\(|,)", name, re.IGNORECASE)
    if not m:
        return None
    key = re.sub(r"\s+", " ", m.group(1)).strip()
    return key or None


def one_c_base(offers: list[Any], client_offer: Any) -> str | None:
    """The priced base supply of the same configuration: its name holds the configuration words and «лиценз», not
    «клиентск», not «USB» (unless the client licence is the USB one), not an update or support line. Electronic
    delivery first, then the cheapest."""
    name = _name(client_offer)
    key = one_c_key(name)
    if not key:
        return None
    words = [w.lower() for w in re.findall(r"[А-Яа-яЁёA-Za-z]{4,}", key)]
    usb = "usb" in name.lower()
    best: list[tuple[int, float, str]] = []
    for o in offers:
        n = _name(o)
        low = n.lower()
        price = _g(o, "price")
        if not price or "клиентск" in low or not all(w in low for w in words) or "лиценз" not in low:
            continue
        if ("usb" in low) != usb or re.search(r"обновлен|сопровожд|итс|техподдерж|upgrade|апгрейд", low):
            continue
        try:
            p = float(str(price))
        except ValueError:
            continue
        best.append((0 if "электронн" in low else 1, p, str(_g(o, "offer_id") or _g(o, "id"))))
    best.sort()
    return best[0][2] if best else None


def mdaemon_base(offers: list[Any], addon: Any) -> str | None:
    """The cheapest priced MDaemon Messaging Server offer (the add-on needs the server)."""
    best = []
    for o in offers:
        low = _name(o).lower()
        if "messaging server" in low and _g(o, "price") and not MDAEMON_ADDON_RE.search(low) \
                and not re.search(r"продлен|renewal|upgrade", low):
            best.append((float(str(_g(o, "price"))), str(_g(o, "offer_id") or _g(o, "id"))))
    best.sort()
    return best[0][1] if best else None


def find(card_offer: Any, dialog_text: str, offers_of: Callable[[Any], list[Any]]) -> Dep | None:
    """The dependency rule of one card for this dialog, or None. offers_of(offer) gives the offers to search for the
    base (the card's own line, the vendor's lines)."""
    name = _name(card_offer)
    no_base = bool(NO_BASE_RE.search(dialog_text or ""))
    if ONE_C_CLIENT_RE.search(name):
        if not no_base:
            return None
        base = one_c_base(offers_of(card_offer), card_offer)
        if base:
            return Dep("1c", base, None)
        return Dep("1c", None, "Клиентские лицензии 1С работают только вместе с основной поставкой конфигурации: "
                               "состав поставки уточнит менеджер.")
    if MDAEMON_ADDON_RE.search(name):
        if not no_base:
            return None
        base = mdaemon_base(offers_of(card_offer), card_offer)
        return Dep("mdaemon", base, None if base else "Дополнение работает только с сервером MDaemon Messaging "
                                                      "Server: состав уточнит менеджер.")
    if TERMIDESK_CONN_RE.search(name):
        return Dep("termidesk", None, "Лицензии диспетчера подключений считаются на подключения; серверная часть "
                                      "(балансировщик нагрузки Термидеск Коннект) считается отдельно, её конфигурацию "
                                      "подтвердит менеджер.")
    return None


CONSOLE_LINES = [
    (re.compile(r"kaspersky\s+security\s+center|\bksc\b|касперск\w*\s+(?:security\s+)?центр\w*|консол\w+\s+касперск",
                re.IGNORECASE),
     re.compile(r"kaspersky|касперск", re.IGNORECASE),
     "Консоль Kaspersky Security Center входит в лицензию Kaspersky Endpoint Security бесплатно, отдельно её покупать "
     "не нужно."),
    (re.compile(r"центр\w*\s+управлени", re.IGNORECASE), re.compile(r"dr\.?\s?web|доктор\s+веб", re.IGNORECASE),
     "«Центр управления» Dr.Web входит в комплект, когда он есть в названии позиции; в остальных случаях состав "
     "уточнит менеджер."),
]


def console_line(client_text: str, card_names: list[str]) -> str | None:
    """A free console the client asks about (KSC with KES, Dr.Web «Центр управления»): one line, nothing to buy."""
    for ask, vendor, line in CONSOLE_LINES:
        if ask.search(client_text or "") and (vendor.search(client_text or "") or any(vendor.search(n) for n in card_names)):
            return line
    return None


def drop_answered_base_question(text: str, dialog_text: str) -> str:
    """Never ask «Вам нужна платформа?» after the client said he has no 1С (a code check: the slot is filled)."""
    if not NO_BASE_RE.search(dialog_text or ""):
        return text
    from app.agent import compose  # noqa: PLC0415
    return compose.drop_sentences(text, lambda s: s.rstrip().endswith("?") and bool(BASE_Q_RE.search(s)),
                                  keep_if_empty=False)
