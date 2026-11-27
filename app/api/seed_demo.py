"""Seed the demonstration dialogs of the read-only manager screen (`/manager.html?demo=1`).

Usage: python -m app.api.seed_demo [--path var/demo_dialogs.sqlite]

The scenes are the scripted scenes of the demo (web/mock.js): the owner's check scenario, MDaemon, a discount
request, a tender, a product with no price, an operator call, a specification. All texts are MADE UP for the demo:
no real client request, no dialog of a real visitor. The cards are real feed offers (2026-11-25). Each dialog has a
fixed id «demo-…» and a mark in `demo_marks` (demo=1). The command is idempotent: it deletes and writes the same
dialogs again, with times relative to now (the waiting timers on the screen stay a few minutes old).
"""
from __future__ import annotations

import argparse
import json
import threading
import time
from pathlib import Path
from typing import Any

from app.api import opsdb

LEGAL = "Позиция для юридических лиц: физическому лицу её не продают, нужен вариант для физлиц или менеджер."
AI_NOTE = "Вам отвечает ИИ-ассистент магазина. Если нужен человек, нажмите «Позвать оператора»."
OWNER_TAIL = "Я передал запрос: менеджер свяжется с вами и подготовит коммерческое предложение."
_lock = threading.Lock()


def card(**o: Any) -> dict:
    priced = bool(o.get("price"))
    base = {"price_text": f"{o['price']} ₽" if priced else "цена по запросу",
            "availability": "в наличии" if priced else "цена по запросу · только через менеджера",
            "can_buy": priced, "buy_url": o.get("url") if priced else None, "quantity": None, "total": None,
            "covers": None, "covers_text": None}
    if not priced:
        base["note"] = "на сайте сейчас не купить: цену даст менеджер"
    return {**base, **o}


KES_STD = card(offer_id="4986", name="Kaspersky Endpoint Security для бизнеса Стандартный базовая лицензия на 1 год. "
               "Количество узлов", article="KL4863RAQFS", is_russian=True, price="2715.30", unit="за единицу",
               url="https://store.softline.ru/kaspersky/kl4863laqfs-4986/", quantity=50, total="135765", covers=50,
               covers_text="для 50 узлов", buyer_note=LEGAL,
               why="защищает рабочие места и файловые серверы Windows, отдельная защита почты Exchange не входит")
KS_MAIL = card(offer_id="3850", name="Kaspersky Security для почтовых серверов базовая лицензия на 1 год по количеству "
               "почтовых адресов", article="KL4313RAQFS", is_russian=True, price="1670.94", unit="за единицу",
               url="https://store.softline.ru/kaspersky/kl4313raqfs-3850/", quantity=50, total="83547", covers=50,
               covers_text="для 50 почтовых адресов", buyer_note=LEGAL)
DRWEB_50 = card(offer_id="229556", name="Доктор Веб Комплексная защита + Центр управления на 1 год на 50 ПК",
                article="LBW-BC-12M-50-A3", is_russian=True, price="80818.40", unit="за пакет на 50",
                url="https://store.softline.ru/drweb/lbw-bc-12m-50-a3-229556/", quantity=1, total="80818.40",
                covers=50, covers_text="пакет на 50 ПК", buyer_note=LEGAL,
                why="закрывает и файлы, и почту: в комплект входит защита почтового сервера, российский вендор")
MDAEMON_30 = card(offer_id="19577", name="MDaemon Technologies, Ltd. MDaemon Messaging Server (лицензия с подпиской на "
                  "обновления на 1 год), 30 пользователей", article="ID Store 19577", price="87396",
                  unit="за пакет на 30", url="https://store.softline.ru/alt-n-technologies-ltd/-19577/", quantity=1,
                  total="87396", covers=30, covers_text="пакет на 30 пользователей", buyer_note=LEGAL)
SOLARWINDS = card(offer_id="284573", name="SolarWinds Security Event Manager, SEM (подписка на 1 год), до 800 узлов",
                  article="ID Store 284573", price=None, unit="за комплект",
                  url="https://store.softline.ru/solarwinds/101844-284573/")


def coupon(c: dict) -> dict:
    p = float(c["price"])
    out = {**c, "coupon_code": "STORE5", "coupon_percent": 5, "price_after_coupon": f"{p * 0.95:.2f}"}
    if c.get("total"):
        out["total_after_coupon"] = f"{float(c['total']) * 0.95:.2f}"
    return out


SRC_FEED_KES = {"id": "offer:4986", "title": KES_STD["name"], "url": KES_STD["url"]}
SRC_FEED_DRWEB = {"id": "offer:229556", "title": DRWEB_50["name"], "url": DRWEB_50["url"]}
SRC_KASPERSKY = {"id": "ru:kaspersky", "title": "Kaspersky Endpoint Security: Лаборатория Касперского, российский "
                 "вендор", "url": "https://reestr.digital.gov.ru/reestr/?PROD_NAME=Kaspersky"}
SRC_DRWEB = {"id": "ru:drweb", "title": "Доктор Веб: российский вендор (по данным каталога)",
             "url": "https://reestr.digital.gov.ru/reestr/"}
SRC_CARD_MD = {"id": "card:19577-f0", "title": "карточка товара на Store", "url": MDAEMON_30["url"]}
SRC_DISCOUNTS = {"id": "kb:discounts", "title": "Информация об оплате и доставке",
                 "url": "https://store.softline.ru/delivery_info/"}


def ans(text: str, **o: Any) -> dict:
    return {"text": text, "cards": [], "quick_replies": [], "sources": [], "handoff": False, "kp_url": None,
            "confidence": "high", "notice": None, **o}


def step(tool: str, args: dict, summary: str, ms: int = 20, by_model: bool = False) -> dict:
    return {"tool": tool, "args": args, "summary": summary, "ms": ms, "model": by_model}


# Each scene: id, page, list of turns (client text, steps, answer, path), and the final state.
SCENES: list[dict] = [
    {"id": "demo-check", "title": "сценарий заказчика: почта и файлы на 50 сотрудников", "age_min": 9,
     "turns": [
         ("не знаю, что нужно, но хотим защитить почту и файлы на 50 сотрудников",
          [step("need_categories", {"text": "защитить почту и файлы на 50 сотрудников"},
                "сначала один уточняющий вопрос: инфраструктура", 6)],
          ans("Понял: нужно защитить почту и файлы для 50 сотрудников. Какой у вас почтовый сервер: Exchange, свой "
              "Linux-сервер или облачная почта?", quick_replies=["Exchange", "Свой Linux-сервер", "Облачная почта"],
              confidence="medium", notice=AI_NOTE), "one_call"),
         ("Exchange",
          [step("catalog_search", {"query": "защита почтового сервера Exchange и рабочих мест"},
                "6 линеек, потребность: Антивирус для компании", 41)],
          ans("Почта на Exchange, записал. Какие рабочие места защищаем: Windows, macOS или Linux? И какой бюджет: "
              "базовый или средний?", confidence="medium"), "one_call"),
         ("рабочие места Windows, бюджет средний",
          [step("need_variants", {"category_ids": [101, 102], "quantity": 50}, "2 варианта под Windows", 64),
           step("pick_offer", {"line_id": "kaspersky-kes-std", "quantity": 50}, "exact: 4986, 2 715,30 x 50", 18, True),
           step("pick_offer", {"line_id": "drweb-complex", "quantity": 50}, "exact: 229556, пакет на 50 ПК", 21, True)],
          ans("Два варианта на **50 сотрудников**, Windows и почта на Exchange, лицензия на 1 год.\n"
              "- **Kaspersky Endpoint Security Стандартный**: рабочие места и файловые серверы, цена за узел.\n"
              "- **Доктор Веб Комплексная защита**: рабочие места, файлы и почта в одном пакете на 50 ПК.",
              cards=[KES_STD, DRWEB_50], sources=[SRC_FEED_KES, SRC_FEED_DRWEB],
              quick_replies=["А есть российский аналог?", "Берём оба, подготовьте КП"]), "multi"),
         ("а есть ли российский аналог?",
          [step("find_analogs", {"line_id": "kaspersky-kes-std", "russian_only": True},
                "Kaspersky и Доктор Веб: российские", 31, True)],
          ans("Оба варианта уже российские: вендоры «Лаборатория Касперского» и «Доктор Веб», это признак каталога. "
              "Источники по ссылкам ниже.", sources=[SRC_KASPERSKY, SRC_DRWEB],
              quick_replies=["Берём оба, подготовьте КП"]), "one_call"),
     ],
     "draft": ("берём оба, подготовьте КП",
               [step("kp_draft", {"items": [{"offer_id": "4986", "quantity": 50},
                                            {"offer_id": "229556", "quantity": 1}]}, "КП, 2 поз.", 156, True)],
               ans("Черновик КП готов: Kaspersky Endpoint Security Стандартный на 50 узлов и Доктор Веб Комплексная "
                   "защита, пакет на 50 ПК, итого **216 583,40 ₽**.\nМенеджер проверит условия и пришлёт финальную "
                   "версию.", cards=[KES_STD, DRWEB_50], sources=[SRC_FEED_KES, SRC_FEED_DRWEB]),
               "kp", 0.7),
     "kp": [(KES_STD, 50), (DRWEB_50, 1)]},
    {"id": "demo-spec", "title": "спецификация из трёх артикулов", "age_min": 6,
     "turns": [],
     "draft": ("посчитайте: KL4863RAQFS 50 шт., KL4313RAQFS 50 шт., LBW-BC-12M-50-A3 1 шт.",
               [step("lookup_list", {"items": [{"code": "KL4863RAQFS", "quantity": 50},
                                                {"code": "KL4313RAQFS", "quantity": 50},
                                                {"code": "LBW-BC-12M-50-A3", "quantity": 1}]},
                     "найдено 3 из 3, с ценой 3", 44)],
               ans("Все три позиции найдены и посчитаны:\n\n1. Kaspersky Endpoint Security для бизнеса Стандартный, "
                   "1 год, 50 узлов.\n2. Kaspersky Security для почтовых серверов, 1 год, 50 почтовых адресов.\n"
                   "3. Доктор Веб Комплексная защита + Центр управления, 1 год, пакет на 50 ПК.\n\nМогу подготовить "
                   "черновик КП для проверки менеджером.", cards=[KES_STD, KS_MAIL, DRWEB_50],
                   sources=[SRC_FEED_KES, SRC_FEED_DRWEB], quick_replies=["Подготовить КП"]),
               "price", 1.6, "notice")},
    {"id": "demo-mdaemon", "title": "точная версия: MDaemon Standard", "age_min": 40,
     "turns": [
         ("нужен MDaemon Standard на 25 пользователей на год",
          [step("catalog_search", {"query": "MDaemon Standard", "quantity": 25}, "1 линейка: Почтовый сервер", 52),
           step("line_variants", {"line_id": "alt-n-technologies-ltd/mdaemon"}, "15 предложений, открыто: band", 37,
                True),
           step("pick_offer", {"line_id": "alt-n-technologies-ltd/mdaemon", "quantity": 25},
                "exact: MDaemon Messaging Server, 30 пользователей", 19, True)],
          ans("Редакции Standard у MDaemon в каталоге нет. Доступна лицензия **MDaemon Messaging Server**: новая, на "
              "1 год. Пакета ровно на 25 пользователей нет, поэтому ближайший на 30 пользователей. Оформить на 30 "
              "пользователей за 87 396 ₽?", cards=[MDAEMON_30], sources=[SRC_CARD_MD],
              quick_replies=["Да, оформить КП", "Нужен другой вариант"], confidence="medium", notice=AI_NOTE),
          "multi", {"outcome": "sent", "wait": 72}),
     ]},
    {"id": "demo-discount", "title": "скидка 15 %", "age_min": 4, "handoff": ("special_terms", 3.2),
     "turns": [
         ("сколько стоит KL4863RAQFS на 50 узлов?",
          [step("lookup_list", {"items": [{"code": "KL4863RAQFS", "quantity": 50}]}, "найдено 1 из 1, с ценой 1", 21)],
          ans("KL4863RAQFS: Kaspersky Endpoint Security для бизнеса Стандартный на 1 год, 50 узлов, итого 135 765 ₽.",
              cards=[KES_STD], sources=[SRC_FEED_KES], notice=AI_NOTE), "fast_exact",
          {"outcome": "edited", "wait": 95}),
         ("дадите скидку 15 %?",
          [step("kb_search", {"query": "Скидки при покупке лицензий"}, "3 записи", 7),
           step("handoff", {"code": "special_terms", "reason": "клиент просит скидку 15 %"}, "в очереди менеджера", 1,
                True)],
          ans("Скидку 5 % даю сразу: купон STORE5, цена с ним показана в карточке. Скидку 15 % согласует менеджер. "
              "Я передал ему диалог, он ответит здесь, в этом чате.", cards=[coupon(KES_STD)],
              sources=[SRC_DISCOUNTS], coupon={"code": "STORE5", "percent": 5}, handoff=True,
              handoff_code="special_terms"), "one_call"),
     ],
     "summary": "Причина: клиент просит скидку 15 %\nКлиенту нужно сейчас: скидка 15 % на KES Стандартный, 50 узлов\n"
                "Предложено: Kaspersky Endpoint Security для бизнеса Стандартный (id 4986): 50 × 2715.30 = 135765 руб., "
                "покрывает 50\nОткрытый вопрос клиента: «дадите скидку 15 %?»"},
    {"id": "demo-tender", "title": "закупка по 44-ФЗ", "age_min": 14, "handoff": ("tender", 12),
     "turns": [
         ("закупаем по 44-ФЗ, нужно КП на 100 лицензий Kaspersky Endpoint Security Стандартный для тендера",
          [step("guard", {}, "тендер: передача менеджеру", 2)],
          ans("Закупки по 44-ФЗ ведёт менеджер: " + OWNER_TAIL, handoff=True, handoff_code="tender", notice=AI_NOTE),
          "fast_tender"),
     ],
     "summary": "Причина: тендер / госзакупка\nКлиенту нужно сейчас: КП для тендера по 44-ФЗ, KES Стандартный, "
                "100 лицензий\nОткрытый вопрос клиента: «закупаем по 44-ФЗ, нужно КП на 100 лицензий Kaspersky Endpoint "
                "Security Стандартный для тендера»"},
    {"id": "demo-noprice", "title": "позиция без цены", "age_min": 2, "handoff": ("no_price", 1.2),
     "turns": [
         ("нужен SolarWinds Security Event Manager на 800 узлов на год",
          [step("catalog_search", {"query": "SolarWinds Security Event Manager", "quantity": 800}, "1 линейка", 10),
           step("handoff", {"code": "no_price"}, "в очереди менеджера", 0, True)],
          ans("SolarWinds Security Event Manager есть в каталоге, на 12 месяцев есть пакет до 800 узлов. Цены на эту "
              "позицию на сайте нет, поэтому купить её на сайте сейчас нельзя. " + OWNER_TAIL, cards=[SOLARWINDS],
              handoff=True, handoff_code="no_price", notice=AI_NOTE), "multi"),
     ],
     "summary": "Причина: SolarWinds Security Event Manager: цена по запросу\nКлиенту нужно сейчас: SolarWinds SEM, "
                "800 узлов, 1 год\nПредложено: SolarWinds Security Event Manager, SEM (id 284573): цена по запросу\n"
                "Открытый вопрос клиента: «нужен SolarWinds Security Event Manager на 800 узлов на год»"},
    {"id": "demo-operator", "title": "клиент позвал оператора", "age_min": 25, "handoff": ("client_request", 20),
     "replied": "Здравствуйте! Это менеджер магазина. Подскажите, лицензия нужна новая или продление текущей?",
     "turns": [
         ("нужна защита для 10 компьютеров в офисе",
          [step("need_categories", {"text": "защита для 10 компьютеров"}, "вариант под Windows", 8)],
          ans("Для 10 рабочих мест подойдёт Kaspersky Endpoint Security для бизнеса Стандартный. Нужна новая "
              "лицензия или продление?", quick_replies=["Новая", "Продление"], confidence="medium", notice=AI_NOTE),
          "one_call"),
         ("Позвать оператора", [step("operator", {"via": "button"}, "передан оператору", 0)],
          ans("Передал диалог оператору. Он ответит здесь, в этом чате; всё, что мы уже обсудили, он видит.",
              handoff=True, handoff_code="client_request"), "fast_operator"),
     ],
     "summary": "Причина: клиент просит оператора (кнопка)\nКлиенту нужно сейчас: защита 10 рабочих мест\n"
                "Открытый вопрос клиента: «нужна защита для 10 компьютеров в офисе»"},
]


def _clear(st: Any, did: str) -> None:
    with st.lock:
        for t in ("messages", "steps", "kps", "unanswered", "kb_added"):
            st.db.execute(f"DELETE FROM {t} WHERE dialog_id=?", (did,))
        st.db.execute("DELETE FROM dialogs WHERE id=?", (did,))
        for t in ("review_log", "turn_costs", "copilot_drafts"):
            st.db.execute(f"DELETE FROM {t} WHERE dialog_id=?", (did,))
        st.db.execute("DELETE FROM manager_claims WHERE dialog_id=?", (did,))
        st.db.commit()



def _add_turn(st: Any, did: str, turn: int, text: str, steps: list, a: dict, path: str, t: float) -> None:
    with st.lock:
        st.db.execute("INSERT INTO messages(dialog_id, ts, role, content, masked, meta) VALUES (?,?,?,?,?,?)",
                      (did, t, "user", text, text, "{}"))
        for i, s in enumerate(steps, 1):
            st.db.execute("INSERT INTO steps(dialog_id, ts, turn, n, tool, args, result_summary, result_size, ms, "
                          "tokens_in, tokens_out, cost_rub, tokens_cached) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                          (did, t + 1, turn, i, s["tool"], json.dumps(s["args"], ensure_ascii=False), s["summary"],
                           0, s["ms"], 2100 if s["model"] else 0, 140 if s["model"] else 0,
                           0.03 if s["model"] else 0.0, 0))
        st.db.commit()


def _meta(a: dict, path: str) -> dict:
    calls = 0 if path.startswith("fast_") else 1 if path == "one_call" else 2
    return {"cards": [c["offer_id"] for c in a.get("cards") or []], "sources": [s["id"] for s in a.get("sources") or []],
            "quick_replies": a.get("quick_replies") or [], "handoff": a.get("handoff"),
            "handoff_code": a.get("handoff_code"), "outcome": "handoff" if a.get("handoff") else
            "offer" if a.get("cards") else "clarify", "confidence": a.get("confidence"), "path": path, "calls": calls, **({"operator_request": "button"} if path == "fast_operator" else {}),
            "turn_usage": {"ms": 4200 if calls else 300, "calls": calls, "tokens_in": 3100 * calls,
                           "tokens_out": 220 * calls, "cost_rub": 0.07 * calls, "model": "demo"}}


def demo_kp(st: Any, did: str, rows: list[dict], db_path: Path) -> str:
    """Build the КП PDF of a demo dialog (made-up dialog, real feed offers) and store it as a draft КП row."""
    import datetime as dt  # noqa: PLC0415
    from decimal import Decimal  # noqa: PLC0415

    from app.kp.kp import KPItem, build_kp  # noqa: PLC0415
    items = [KPItem(article=c["article"], name=c["name"], quantity=int(q), unit_price=Decimal(c["price"]),
                    note=c.get("covers_text") if int(q) == 1 else None) for c, q in rows]
    out_dir = Path(db_path).parent / "demo_kp"
    res = build_kp(items, client_name=None, payment_terms="100% предоплата", delivery_term="уточнит менеджер",
                   valid_until=dt.date.today() + dt.timedelta(days=5), out_dir=str(out_dir))
    with st.lock:
        st.db.execute("DELETE FROM kps WHERE dialog_id=?", (did,))
        st.db.commit()
    agent_rows = [{"article": c["article"], "name": c["name"], "quantity": int(q), "price": c["price"]}
                  for c, q in rows]
    return st.add_kp(did, str(getattr(res, "path", res)), agent_rows)


def seed(path: str | Path | None = None, now: float | None = None) -> list[str]:
    from app.agent.memory import DialogStore  # noqa: PLC0415
    from app.api import demo  # noqa: PLC0415
    from app.api.manager import CLAIMS_SQL  # noqa: PLC0415
    p = Path(path) if path else demo.demo_path()
    now = now or time.time()
    with _lock:
        st = DialogStore(p)
        opsdb.ready(st)
        with st.lock:
            st.db.execute(demo.MARKS_SQL)
            st.db.execute(CLAIMS_SQL)
            st.db.commit()
        ids = []
        for sc in SCENES:
            did = sc["id"]
            _clear(st, did)
            t0 = now - sc["age_min"] * 60
            with st.lock:
                st.db.execute("INSERT INTO dialogs(id, created, updated, page_url, dialog_key) VALUES (?,?,?,?,?)",
                              (did, t0, t0, "https://store.softline.ru/", "demo-key-" + did))
                st.db.commit()
            turns = sc["turns"]
            n = len(turns) + (1 if sc.get("draft") else 0)
            span = (sc["age_min"] - (sc.get("handoff") or (None, 0))[1]) * 60 if sc.get("handoff") else \
                sc["age_min"] * 60 - 60
            gap = max(20.0, span / max(1, n))
            t = t0
            for i, tr in enumerate(turns, 1):
                text, steps, a, path = tr[:4]
                rv = tr[4] if len(tr) > 4 else None
                if sc.get("handoff") and a.get("handoff"):
                    t = now - sc["handoff"][1] * 60
                _add_turn(st, did, i, text, steps, a, path, t)
                meta = _meta(a, path)
                rendered = dict(a)
                rendered["turn_usage"] = meta["turn_usage"]
                if a.get("cards") and any(c.get("price") for c in a["cards"]):
                    rendered["price_time"] = "25.11.2026 14:00 МСК"
                if rv:
                    rendered["reviewed"] = {"outcome": rv["outcome"], "by": "Анна (демо)", "at": t + rv["wait"]}
                    meta.update(approved_by_manager=True, review={"outcome": rv["outcome"], "by": "Анна (демо)"})
                    opsdb.execute(st, "INSERT INTO review_log(dialog_id, created, decided, outcome, author, reason) "
                                      "VALUES (?,?,?,?,?,?)", (did, t + 4, t + 4 + rv["wait"], rv["outcome"],
                                                               "Анна (демо)", "price"))
                at = t + 4 + (rv["wait"] if rv else 0)
                with st.lock:
                    st.db.execute("INSERT INTO messages(dialog_id, ts, role, content, masked, meta) VALUES "
                                  "(?,?,?,?,?,?)", (did, at, "assistant", a["text"], None,
                                                    json.dumps({**meta, "rendered": rendered}, ensure_ascii=False)))
                    st.db.commit()
                t += gap
            if sc.get("draft"):
                text, steps, a, reason, wait_min = sc["draft"][:5]
                td = now - wait_min * 60 - 6
                _add_turn(st, did, len(turns) + 1, text, steps, a, "multi", td)
                meta = _meta(a, "one_call")
                rid = opsdb.execute(st, "INSERT INTO review_log(dialog_id, created, outcome, reason) VALUES "
                                        "(?,?,?,?)", (did, td + 6, "pending", reason))
                draft = {**a, "price_time": "25.11.2026 14:00 МСК", "meta": meta,
                         "turn_usage": meta["turn_usage"], "review": {"id": rid, "created": td + 6, "reason": reason}}
                kp_rows = sc.get("kp")
                if kp_rows:  # a real PDF by the template, built by the same generator as the product's КП
                    try:
                        kp_id = demo_kp(st, did, kp_rows, p)
                        draft["kp_url"] = f"/api/manager/demo/kp/{kp_id}.pdf"
                    except Exception as e:  # noqa: BLE001  the demo works with no PDF
                        import logging  # noqa: PLC0415
                        logging.getLogger("podbor.demo").warning("demo kp: %s", e)
                st.set_draft(did, draft)
                st.update_slots(did, {"quantity": 50, "need": "защита почты и файлов", "platform": "Windows"})
            if sc.get("handoff"):
                code, _age = sc["handoff"]
                st.set_status(did, "handoff", reason=sc["summary"].split("\n")[0].removeprefix("Причина: "),
                              summary=sc["summary"], code=code)
                st.set_outcome(did, "handoff")
            else:
                st.set_outcome(did, "offer")
            if sc.get("replied"):
                with st.lock:
                    st.db.execute("INSERT INTO messages(dialog_id, ts, role, content, masked, meta) VALUES "
                                  "(?,?,?,?,?,?)", (did, now - 60 * 12, "manager", sc["replied"], None, "{}"))
                    st.db.commit()
                st.mark_manager_replied(did)
                st.set_status(did, "open")
            with st.lock:
                st.db.execute("UPDATE dialogs SET updated=?, turns=?, busy_ms=?, confidence=?, usage=? WHERE id=?",
                              (now - 60 * min(sc["age_min"], 3), n, 4200 * n, "medium" if sc["id"] == "demo-operator" else "high",
                               json.dumps({"calls": 2 * n, "tokens_in": 6200 * n, "tokens_out": 440 * n,
                                           "cost_rub": 0.14 * n}), did))
                st.db.execute("INSERT OR REPLACE INTO demo_marks(dialog_id, demo, scene) VALUES (?,?,?)",
                              (did, 1, sc["title"]))
                st.db.commit()
            ids.append(did)
        opsdb.set_setting(st, "demo_seeded_at", str(now))
        st.db.close()
    demo._STORE.clear()
    return ids


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--path", default=None)
    a = ap.parse_args(argv)
    ids = seed(a.path)
    print(json.dumps({"ok": True, "dialogs": ids}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
