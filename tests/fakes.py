"""In-memory fakes of the catalog, the knowledge base, the КП builder and the LLM.

They follow the contracts of SPEC sections 4, 5 and 7. Tests run with no
network and no model key.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.agent.llm import LLMResponse, ToolCall, Usage

SHOP = "https://store.softline.ru"

CATEGORIES = [
    {"id": 10, "path": "Безопасность / Антивирусы для бизнеса", "n_offers": 4, "n_priced": 4, "n_lines": 2},
    {"id": 20, "path": "Безопасность / Защита почты", "n_offers": 1, "n_priced": 1, "n_lines": 1},
    {"id": 30, "path": "Серверное ПО / Почтовые серверы", "n_offers": 2, "n_priced": 1, "n_lines": 1},
    {"id": 40, "path": "Резервное копирование", "n_offers": 2, "n_priced": 2, "n_lines": 2},
]

LINES = {
    "kes-std": {"line_id": "kes-std", "title": "Kaspersky Endpoint Security для бизнеса Стандартный",
                "vendor": "Kaspersky", "category_id": 10, "is_russian": True,
                "russian_source": "реестр отечественного ПО, запись №2081", "russian_url": "https://reestr.digital.gov.ru/reestr/301563/"},
    "drweb-dss": {"line_id": "drweb-dss", "title": "Dr.Web Desktop Security Suite", "vendor": "Doctor Web",
                  "category_id": 10, "is_russian": True, "russian_source": "реестр отечественного ПО, запись №1328",
                  "russian_url": "https://reestr.digital.gov.ru/reestr/302136/"},
    "ksms": {"line_id": "ksms", "title": "Kaspersky Security для почтовых серверов", "vendor": "Kaspersky",
             "category_id": 20, "is_russian": True, "russian_source": "реестр отечественного ПО, запись №2081",
             "russian_url": "https://reestr.digital.gov.ru/reestr/301563/"},
    "mdaemon": {"line_id": "mdaemon", "title": "MDaemon Messaging Server", "vendor": "MDaemon Technologies",
                "category_id": 30, "is_russian": False, "russian_source": None, "russian_url": None},
    "acronis": {"line_id": "acronis", "title": "Acronis Cyber Protect Standard", "vendor": "Acronis",
                "category_id": 40, "is_russian": False, "russian_source": None, "russian_url": None},
    "kiber": {"line_id": "kiber", "title": "Кибер Бэкап Стандартный", "vendor": "Киберпротект",
              "category_id": 40, "is_russian": True, "russian_source": "реестр отечественного ПО, запись №4250",
              "russian_url": "https://reestr.digital.gov.ru/reestr/303210/"},
}


def _offer(oid, line_id, name, article, price, band, edition=None, kind="new", term=12, available=True):
    return {
        "offer_id": oid, "line_id": line_id, "display_name": name, "article": article,
        "price": Decimal(price) if price else None, "available": available,
        "band_from": band[0], "band_to": band[1], "qty_min": band[0], "qty_max": band[1],
        "price_unit": "per_unit", "edition": edition, "license_kind": kind, "term_months": term,
        "org_type": "commercial", "url": f"{SHOP}/offer/{oid}",
    }


OFFERS = {o["offer_id"]: o for o in [
    _offer("1001", "kes-std", "Kaspersky Endpoint Security для бизнеса Стандартный, 10-14 узлов, 1 год", "KL4863RAKFS", "3100", (10, 14)),
    _offer("1002", "kes-std", "Kaspersky Endpoint Security для бизнеса Стандартный, 50-99 узлов, 1 год", "KL4863RAQFS", "2650", (50, 99)),
    _offer("1003", "kes-std", "Kaspersky Endpoint Security для бизнеса Стандартный, 50-99 узлов, 1 год, продление", "KL4863RAQFR", "1900", (50, 99), kind="renewal"),
    _offer("2001", "drweb-dss", "Dr.Web Desktop Security Suite, Комплексная защита, 50 ПК, 1 год", "LBW-BC-12M-50-A3", "2400", (50, 50)),
    _offer("3001", "ksms", "Kaspersky Security для почтовых серверов, 50-99 ящиков, 1 год", "KL4313RAQFS", "1250", (50, 99)),
    _offer("4001", "mdaemon", "MDaemon Messaging Server Pro, 50 пользователей", "", None, (1, 1), edition="Pro", term=0),
    _offer("4002", "mdaemon", "MDaemon Messaging Server Enterprise, 50 пользователей", "MD-ENT-50", "98000", (1, 1), edition="Enterprise", term=0),
    _offer("5001", "acronis", "Acronis Cyber Protect Standard Workstation, 1 год", "", "4300", (1, 999)),
    _offer("6001", "kiber", "Кибер Бэкап Стандартный для рабочей станции, бессрочная", "KB-WS-STD", "5200", (1, 999), term=0),
]}

NEEDS = [
    ("почт", "Защита почты", [20]),
    ("почтов", "Почтовый сервер", [30]),
    ("файл", "Защита файлов и рабочих мест", [10, 40]),
    ("антивирус", "Антивирус для компании", [10]),
    ("резерв", "Резервное копирование", [40]),
]


def _line_hit(line_id: str) -> dict:
    line = LINES[line_id]
    offers = [o for o in OFFERS.values() if o["line_id"] == line_id]
    priced = [o["price"] for o in offers if o["price"]]
    cat = next(c for c in CATEGORIES if c["id"] == line["category_id"])
    return {**line, "category_path": cat["path"], "n_offers": len(offers), "n_priced": len(priced),
            "price_min": min(priced) if priced else None}


class FakeCatalog:
    """Small catalog with the shapes of SPEC section 4."""

    def __init__(self):
        self.calls: list[tuple[str, Any]] = []

    def categories(self):
        return [dict(c) for c in CATEGORIES]

    def search_lines(self, query=None, *, category_ids=None, vendor=None, russian_only=False,
                     product_type=None, priced_only=False, limit=8):
        self.calls.append(("search_lines", query, category_ids))
        q = (query or "").lower()
        out = []
        for lid, line in LINES.items():
            cat_path = next(c["path"] for c in CATEGORIES if c["id"] == line["category_id"]).lower()
            hay = f'{line["title"]} {line["vendor"]} {cat_path}'.lower()
            if category_ids and line["category_id"] not in category_ids:
                continue
            if q and not any(w[:4] in hay for w in q.split()):
                continue
            if russian_only and not line["is_russian"]:
                continue
            if vendor and vendor.lower() not in line["vendor"].lower():
                continue
            out.append(_line_hit(lid))
        return out[:limit]

    def lookup(self, codes):
        res = []
        for code in codes:
            c = code.lower().rstrip("*")
            hit = next((o for o in OFFERS.values() if o["article"] and o["article"].lower().startswith(c)), None)
            if hit:
                res.append({"code": code, "status": "found", "offer_id": hit["offer_id"], "line_id": hit["line_id"],
                            "display_name": hit["display_name"]})
                continue
            line = next((ln for ln in LINES.values() if c and c in ln["title"].lower()), None)
            if line:
                res.append({"code": code, "status": "found", "line_id": line["line_id"], "display_name": line["title"]})
            else:
                res.append({"code": code, "status": "not_found"})
        return res

    def _filter(self, line_id, slots):
        offers = [o for o in OFFERS.values() if o["line_id"] == line_id]
        nearest = {}
        for key in ("edition", "license_kind", "term_months", "org_type"):
            val = slots.get(key)
            if val is None:
                continue
            kept = [o for o in offers if str(o[key]).lower() == str(val).lower()]
            if not kept:
                nearest[key] = sorted({o[key] for o in offers if o[key] is not None}, key=str)
            else:
                offers = kept
        return offers, nearest

    def line_variants(self, line_id, **slots):
        offers, nearest = self._filter(line_id, slots)
        dims = {k: sorted({o[k] for o in offers if o[k] is not None}, key=str)
                for k in ("edition", "license_kind", "term_months", "org_type")}
        dims["band"] = sorted({f'{o["band_from"]}-{o["band_to"]}' for o in offers})
        return {"line": _line_hit(line_id), "dimensions": dims,
                "open_slots": [k for k, v in dims.items() if len(v) > 1], "offers": offers[:12],
                "n_offers": len(offers), "n_priced": sum(1 for o in offers if o["price"]), "nearest": nearest}

    def pick_offer(self, line_id, *, quantity=None, **slots):
        self.calls.append(("pick_offer", line_id, quantity, slots))
        offers, nearest = self._filter(line_id, slots)
        if nearest:
            return {"status": "no_match", "offer": None, "nearest": nearest, "open_slots": [],
                    "explain": "нет такого значения"}
        if quantity is not None:
            offers = [o for o in offers if o["qty_min"] <= quantity <= o["qty_max"]] or offers
        kinds = {o["license_kind"] for o in offers}
        if len(offers) > 1 and len(kinds) > 1:
            return {"status": "ambiguous", "offer": None, "open_slots": ["license_kind"], "nearest": {},
                    "explain": "новая или продление"}
        offer = offers[0]
        if offer["price"] is None:
            return {"status": "no_price", "offer": offer, "quantity": quantity, "unit_price": None, "total": None,
                    "open_slots": [], "nearest": {}, "explain": "цена по запросу"}
        q = quantity or 1
        return {"status": "exact", "offer": offer, "quantity": q, "unit_price": offer["price"],
                "total": offer["price"] * q, "open_slots": [], "nearest": {},
                "explain": f'диапазон {offer["band_from"]}-{offer["band_to"]}'}

    def get_offer(self, offer_id):
        return OFFERS.get(str(offer_id))

    def analogs(self, line_id, *, russian_only=False, limit=5):
        if line_id not in LINES:
            return []
        cat = LINES[line_id]["category_id"]
        return [_line_hit(lid) for lid, ln in LINES.items()
                if ln["category_id"] == cat and lid != line_id and (ln["is_russian"] or not russian_only)][:limit]

    def need_categories(self, text):
        t = text.lower()
        return [{"need": title, "category_ids": ids, "questions": ["Сколько пользователей?", "Новая лицензия или продление?"]}
                for stem, title, ids in NEEDS if stem in t]


KB_ENTRIES = [
    {"id": "delivery", "title": "Электронная доставка лицензий", "text": "Ключи приходят на почту после оплаты.",
     "source_url": "https://store.softline.ru/delivery_info/"},
    {"id": "vat", "title": "Цены и НДС", "text": "Цены на сайте указаны с НДС, если не указано иное.",
     "source_url": "https://docs.softline.com/ru-ru"},
]


class FakeKB:
    def search(self, query, k=3):
        q = query.lower()
        return [e for e in KB_ENTRIES if any(w in (e["title"] + e["text"]).lower() for w in q.split() if len(w) > 3)][:k]


class FakeKP:
    """Writes a tiny text file instead of a PDF and records the call."""

    def __init__(self, out_dir: Path):
        self.out_dir = Path(out_dir)
        self.calls: list[dict] = []

    def __call__(self, items, client_name=None, payment_terms=None, delivery_term=None, valid_until=None):
        self.out_dir.mkdir(parents=True, exist_ok=True)
        path = self.out_dir / f"kp_{len(self.calls) + 1}.pdf"
        path.write_text(json.dumps([{**i} for i in items], default=str))
        self.calls.append({"items": items, "client_name": client_name})
        return str(path)


@dataclass
class ScriptedLLM:
    """Returns pre-scripted responses; records the messages it saw."""

    script: list[Any]
    seen: list[list[dict]] = field(default_factory=list)
    model: str = "scripted"

    async def chat(self, messages, tools=None, tool_choice=None, **kw):
        self.seen.append([dict(m) for m in messages])
        if not self.script:
            raise AssertionError("ScriptedLLM: script is empty")
        item = self.script.pop(0)
        if callable(item):
            item = item(messages)
        if isinstance(item, LLMResponse):
            return item
        if isinstance(item, dict):  # final JSON answer
            return LLMResponse(content=json.dumps(item, ensure_ascii=False), tool_calls=[], usage=Usage(100, 20))
        if isinstance(item, str):
            return LLMResponse(content=item, tool_calls=[], usage=Usage(100, 20))
        calls = [ToolCall(id=f"c{i}_{len(self.seen)}", name=n, arguments=a) for i, (n, a) in enumerate(item)]
        return LLMResponse(content=None, tool_calls=calls, usage=Usage(100, 10))


def tool(name: str, **args) -> tuple[str, dict]:
    return (name, args)
