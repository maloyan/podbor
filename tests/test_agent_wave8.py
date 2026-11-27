"""Wave 8: the agent uses the new catalog contract and loses the defects of the jury round of 2026-11-26.

Fakes only (one slow block uses var/catalog.sqlite). The client texts are paraphrases, never real client chats.
Items: 1 licence unit, 2 strict fit, 3 add-ons and absent editions, 4 three states of a line, 5 priced offer never
«нет цены», 6 an exact pick reaches the client, 7 text defects, 8 routing, 9 КП delivery, 10 card why, 11 manager
summary, 13 strict code-only cards.
"""
from __future__ import annotations

import os
import re
from decimal import Decimal
from pathlib import Path

import pytest

from app.agent import compose, policy, prompts
from app.agent.llm import LLMError, LLMResponse, ToolCall, Usage
from app.agent.loop import Agent
from app.agent.memory import DialogStore
from app.agent.notify import TelegramNotifier
from app.agent import tools as T
from tests.fakes import OFFERS, FakeCatalog, FakeKB, FakeKP, ScriptedLLM, _line_hit, _offer, tool

ROOT = Path(__file__).resolve().parents[1]

# ---------------------------------------------------------------- an extended fake catalog (the wave-8 contract)

ANYDESK = {
    "9001": {**_offer("9001", "anydesk", "AnyDesk (лицензия на 1 год), Solo", "AD-SOLO", "37358", (1, 999)),
             "unit_kind": "admin", "unit_label": "рабочее место администратора (оператора)", "vendor": "AnyDesk"},
    "9002": {**_offer("9002", "anydesk", "AnyDesk (лицензия), Standard Additional Managed Devices (bundle of 100)",
                      "AD-DEV", "24586", (1, 999)), "unit_kind": "device", "unit_label": "устройство (компьютер)",
             "vendor": "AnyDesk"},
}
MD = {
    "9101": {**_offer("9101", "mdaemon-ms", "MDaemon Messaging Server (1 год), 30 пользователей", "MD-30", "87396",
                      (1, 30), unit="per_pack"), "unit_kind": "user", "unit_label": "пользователь",
             "vendor": "MDaemon Technologies", "delivery": "electronic", "delivery_text": "электронная"},
}
EXTRA = {**ANYDESK, **MD}


class W8Catalog(FakeCatalog):
    """FakeCatalog plus the wave-8 contract: units, an absent edition, add-on lines, suggestions, product_state,
    outside_class and need_variants with mismatch and bundle."""

    def __init__(self, need_result=None):
        super().__init__()
        self.need_result = need_result

    def get_offer(self, offer_id):
        return EXTRA.get(str(offer_id)) or super().get_offer(offer_id)

    def get_line(self, line_id):
        if line_id == "anydesk":
            return {"line_id": "anydesk", "title": "AnyDesk", "vendor": "AnyDesk", "category_id": 10,
                    "n_offers": 2, "n_priced": 2, "is_russian": False, "unit_kind": "admin"}
        if line_id == "mdaemon-ms":
            return {"line_id": "mdaemon-ms", "title": "MDaemon", "vendor": "MDaemon Technologies", "category_id": 30,
                    "n_offers": 1, "n_priced": 1, "is_russian": False, "unit_kind": "user"}
        return super().get_line(line_id)

    def search_lines(self, query=None, **kw):
        q = (query or "").lower()
        if "anydesk" in q or "анидеск" in q:
            return [self.get_line("anydesk")]
        if "mdaemon" in q:
            ea = "Standard" if "standard" in q else None
            base = {**self.get_line("mdaemon-ms"), "edition_absent": ea, "closest": "MDaemon" if ea else None,
                    "note": "Редакции «Standard» в каталоге нет; ближайшее: «MDaemon»" if ea else None}
            addon = {"line_id": "md-as", "title": "MDaemon ActiveSync", "vendor": "MDaemon Technologies",
                     "category_id": 30, "n_offers": 1, "n_priced": 1, "is_addon": True, "addon_of": "MDaemon",
                     "edition_absent": ea, "note": "дополнение к «MDaemon», не сам продукт"}
            return [base, addon]
        return super().search_lines(query, **{k: v for k, v in kw.items() if k in (
            "category_ids", "vendor", "russian_only", "product_type", "priced_only", "limit")})

    def price_offer(self, offer_id, quantity=None, quantity_unit=None):
        o = EXTRA.get(str(offer_id))
        if o is None:
            return super().price_offer(offer_id, quantity)
        if o["price_unit"] == "per_pack":
            if quantity and quantity > o["band_to"]:
                return {"status": "quantity_out_of_band", "offer": o, "quantity": quantity}
            return {"status": "exact", "offer": o, "quantity": 1, "unit_price": o["price"], "total": o["price"],
                    "covers": o["band_to"], "coverage": "reserve" if quantity and quantity < o["band_to"] else "exact"}
        q = quantity or 1
        if o["unit_kind"] == "admin" and q > 1 and not (quantity_unit and "админ" in quantity_unit):
            one = {"status": "exact", "offer": o, "quantity": 1, "unit_price": o["price"], "total": o["price"],
                   "covers": 1}
            return {"status": "ambiguous", "offer": None, "quantity": None, "split_slot": "unit_count",
                    "candidates": [one], "needs_unit_count": True, "unit_kind": "admin",
                    "unit_label": o["unit_label"], "unit_question": "Сколько администраторов (рабочих мест оператора) нужно?"}
        return {"status": "exact", "offer": o, "quantity": q, "unit_price": o["price"], "total": o["price"] * q,
                "covers": q, "coverage": "band"}

    def pick_offer(self, line_id, *, quantity=None, quantity_unit=None, client_type=None, platform=None, **slots):
        if line_id == "anydesk":  # an edition split: both options priced for the client's number (the trap)
            cands = [{"status": "exact", "offer": o, "quantity": quantity or 1, "unit_price": o["price"],
                      "total": o["price"] * (quantity or 1), "covers": quantity or 1} for o in ANYDESK.values()]
            return {"status": "ambiguous", "offer": None, "split_slot": "edition", "split_values": ["Solo", "Standard"],
                    "candidates": cands, "open_slots": ["edition"], "nearest": {}}
        if line_id == "mdaemon-ms":
            return self.price_offer("9101", quantity)
        return super().pick_offer(line_id, quantity=quantity, **slots)

    def lookup(self, codes, vendor=None):
        out = []
        for c in codes:
            if c.lower() == "int-rst-pl":
                out.append({"code": c, "status": "not_found", "suggestions": ["INT-RRS-PL", "INT-RAS-PL"]})
            else:
                out.extend(super().lookup([c]))
        return out

    def product_state(self, text):
        if "r7" in text.lower() or "р7" in text.lower():
            return {"state": "no_price", "line": _line_hit("r7"), "vendor": None, "say": ""}
        return {"state": "not_in_catalog", "line": None, "vendor": None, "say": ""}

    def outside_class(self, text, limit=5, quantity=None):
        if "tableau" not in text.lower():
            return None
        return {"product": "Tableau", "vendor": "Salesforce", "matched": "tableau", "class_id": "backup",
                "class_title": "Резервное копирование", "note": "не аналог, а продукты того же класса",
                "lines": [_line_hit("kiber"), _line_hit("acronis")]}

    def need_variants(self, category_ids, quantity=None, n=2, text=None, hints=None, **slots):
        self.calls.append(("need_variants", text, quantity))
        if self.need_result is not None:
            return self.need_result
        return []


def make_agent(tmp_path, script, catalog=None, kb=None):
    llm = ScriptedLLM(list(script))
    agent = Agent(llm=llm, catalog=catalog or W8Catalog(), kb=kb or FakeKB(), kp_builder=FakeKP(tmp_path / "kp"),
                  store=DialogStore(tmp_path / "d.sqlite"), log_dir=tmp_path / "logs",
                  notifier=TelegramNotifier(None, None))
    return agent, llm


async def run(agent, msg, did=None):
    ev = [e async for e in agent.run_turn(did, msg, None)]
    return [e.data for e in ev if e.type == "answer"][0], [e.data for e in ev if e.type == "done"][0]


def q(text, **kw):
    return {"text": text, "cards": [], "quick_replies": [], "sources": [], "handoff": False, **kw}


@pytest.fixture
def speed_on(monkeypatch):
    monkeypatch.setenv("PREFETCH", "1")
    monkeypatch.setenv("FAST_PATHS", "1")


def ctx_for(cat, text, slots=None):
    from app.agent.checker import Seen
    return T.ToolContext(catalog=cat, kb=FakeKB(), kp_builder=None, store=None, dialog_id="d", seen=Seen(),
                         picks={}, client_text=text, dialog_slots=dict(slots or {}))


# ---------------------------------------------------------------- 1. licence unit

def test_client_units_reads_admins_and_computers():
    units = T.client_units("сколько стоит анидеск для одно системного администратора подключаться до 60 компьютеров")
    assert (1, "администратора", "admin") in [(n, w, k) for n, w, k in units]
    assert any(n == 60 and k == "device" for n, _, k in units)


def test_unit_quantity_never_multiplies_pcs_for_an_admin_licence():
    ctx = ctx_for(W8Catalog(), "доступ для 1 администратора, до 60 компьютеров")
    assert T.unit_quantity(ctx, ANYDESK["9001"], 60) == (1, False)
    ctx2 = ctx_for(W8Catalog(), "удалённый доступ на 60 компьютеров")
    assert T.unit_quantity(ctx2, ANYDESK["9001"], 60) == (1, True)  # admins unknown: price of ONE, ask
    assert T.unit_quantity(ctx2, OFFERS["1002"] | {"unit_kind": "node"}, 60) == (60, False)


def test_needs_unit_count_shows_one_unit_and_the_question():
    cat = W8Catalog()
    ctx = ctx_for(cat, "удалённый доступ на 60 компьютеров")
    data = T._priced_view(cat.price_offer("9001", 60), ctx)
    assert data["needs_unit_count"] and data["quantity"] == 1 and data["total"] == 37358
    assert "администратор" in data["unit_question"] and ctx.unit_ask["offer_id"] == "9001"


async def test_anydesk_model_path_one_admin_not_sixty(tmp_path):
    """Observed: three AnyDesk cards × 60 = up to 7.6 млн ₽. Now: the add-on bundle is dropped, Solo × 1."""
    script = [[tool("pick_offer", line_id="anydesk", quantity=60)],
              q("AnyDesk: {{name:9001}}, сумма {{total:9001}}.", cards=["9001", "9002"])]
    agent, _ = make_agent(tmp_path, script)
    a, _ = await run(agent, "сколько будет стоить AnyDesk для одного системного администратора до 60 компьютеров?")
    by = {c["offer_id"]: c for c in a["cards"]}
    assert "9001" in by and by["9001"]["quantity"] == 1 and Decimal(by["9001"]["total"]) == Decimal("37358")
    assert all(Decimal(c["total"] or 0) < Decimal("1000000") for c in a["cards"])
    assert "2 241 480" not in a["text"]


# ---------------------------------------------------------------- 2. strict fit: mismatch, bundle, range

def _pr(oid, total, **kw):
    o = OFFERS[oid]
    return {"status": "exact", "offer": o, "quantity": kw.pop("quantity", 50), "unit_price": o["price"],
            "total": Decimal(total), "covers": kw.pop("covers", 50), **kw}


async def test_need_variants_bundle_and_mismatch_lines(tmp_path):
    bundle = {"status": "exact", "offer": OFFERS["2001"], "total": Decimal("182500"), "covers_needs": ["почта", "файлы"],
              "bundle": [_pr("2001", "120000", covers_needs=["файлы"]), _pr("3001", "62500", covers_needs=["почта"])]}
    single = _pr("1002", "132500", mismatch=["тип лицензии: продление, а нужна новая"],
                 explain="Клиент назвал диапазон 40-50: цена на верхнюю границу, 50.")
    cat = W8Catalog(need_result=[single, bundle])
    script = [[tool("need_variants", category_ids=[10, 20], quantity=50)],
              q("Подобрал варианты.", cards=["1002", "2001", "3001"])]
    agent, _ = make_agent(tmp_path, script, catalog=cat)
    did = agent.store.create(None, None)
    agent.store.update_slots(did, {"questions_asked": 1, "need": "защита почты и файлов"})
    a, _ = await run(agent, "защитить почту и файлы, 40-50 сотрудников", did)
    t = a["text"]
    assert "не совпадает с запросом" in t and "продление" in t
    assert "вместе закрывают" in t and "182 500 ₽" in t
    assert "Диапазон 40-50 посчитал по верхней границе" in t
    assert all(c.get("why") for c in a["cards"])
    assert "40-50" in (cat.calls[-1][1] or "")  # the client's own words reach need_variants(text=)


# ---------------------------------------------------------------- 3. absent edition, add-ons

async def test_mdaemon_standard_end_to_end_by_code(tmp_path, speed_on):
    agent, llm = make_agent(tmp_path, [])
    a1, d1 = await run(agent, "нужен MDaemon Standard")
    first = compose.split(a1["text"])[0].text
    assert "Standard" in first and "нет" in first and "MDaemon" in a1["text"]
    assert a1["cards"] == [] and a1["text"].rstrip().endswith("?") and "пользовател" in a1["text"]
    assert "ActiveSync" not in a1["text"] and d1["usage"]["calls"] == 0
    a2, _ = await run(agent, "25", d1["dialog_id"])
    assert [c["offer_id"] for c in a2["cards"]] == ["9101"] and "с запасом" in a2["text"]
    a3, _ = await run(agent, "да", d1["dialog_id"])
    assert a3["kp_url"] and not llm.seen


def test_unnamed_addon_lines_are_not_shown_to_the_model():
    cat = W8Catalog()
    ctx = ctx_for(cat, "нужен MDaemon Standard")
    data, _ = T._catalog_search({"query": "MDaemon Standard"}, ctx)
    assert [ln["line_id"] for ln in data["lines"]] == ["mdaemon-ms"]
    assert ctx.edition_absent["word"] == "Standard" and "edition=Standard" in ctx.absent
    assert "ПЕРВОЙ фразой" in data["hint"]


# ---------------------------------------------------------------- 4. three states, outside products, suggestions

async def test_article_suggestions_instead_of_handoff(tmp_path):
    script = [[tool("lookup_list", items=["int-rst-pl"])],
              q("Такой позиции нет в каталоге.", handoff=True, handoff_code="not_in_catalog")]
    agent, _ = make_agent(tmp_path, script)
    a, _ = await run(agent, "сколько стоит int-rst-pl")
    assert not a["handoff"] and "INT-RRS-PL" in a["text"] and a["text"].rstrip().endswith("?")


async def test_no_price_state_replaces_model_unavailable(tmp_path):
    class Down(ScriptedLLM):
        async def chat(self, *a, **k):
            raise LLMError("down")
    agent = Agent(llm=Down([]), catalog=W8Catalog(), kb=FakeKB(), kp_builder=FakeKP(tmp_path / "kp"),
                  store=DialogStore(tmp_path / "d.sqlite"), log_dir=tmp_path / "logs",
                  notifier=TelegramNotifier(None, None))
    a, _ = await run(agent, "сколько стоит Р7-Офис Профессиональный?")
    assert a["handoff"] and a["handoff_code"] == "no_price"
    assert "не могу подобрать" not in a["text"] and "цена по запросу" in a["text"]


async def test_outside_product_gets_same_class_cards(tmp_path):
    script = [[tool("catalog_search", query="Tableau")],
              q("Tableau в каталоге нет.", handoff=True, handoff_code="not_in_catalog")]
    agent, _ = make_agent(tmp_path, script)
    a, _ = await run(agent, "нужен Tableau на 5 рабочих станций")
    assert a["handoff"] and a["cards"] and "того же класса" in a["text"]  # wave 12: the owner's hand-off rule


# ---------------------------------------------------------------- 5. priced offer → never «нет цены»; consent → КП

async def _proposed(agent):
    did = agent.store.create(None, None)
    agent.store.update_slots(did, {"proposed": True, "proposal": ["1002", "3001"], "chosen_offers": ["1002", "3001"],
                                   "quantity": 50, "questions_asked": 1})
    agent.store.save_picks(did, {"1002": {"quantity": 50, "unit_price": "2650", "total": "132500", "name": "KES"},
                                 "3001": {"quantity": 50, "unit_price": "1250", "total": "62500", "name": "KSMS"}})
    agent.store.add_message(did, "assistant", "Два варианта. Какой берём?", meta={"cards": ["1002", "3001"]})
    return did


async def test_analog_question_is_a_code_turn(tmp_path, speed_on):
    agent, llm = make_agent(tmp_path, [])
    did = await _proposed(agent)
    a, d = await run(agent, "а есть ли российский аналог?", did)
    assert d["path"] == "code_analog" and not a["handoff"] and a["sources"] and not llm.seen
    assert "нет цены" not in a["text"].lower()


async def test_model_no_price_handoff_rejected_when_analog_is_priced(tmp_path):
    script = [[tool("find_analogs", line_id="drweb-dss", russian_only=True)],
              q("Точную позицию на 50 мест каталог не вернул, цены нет.", handoff=True, handoff_code="no_price",
                sources=["ru:kes-std"])]
    agent, _ = make_agent(tmp_path, script)
    did = agent.store.create(None, None)
    agent.store.update_slots(did, {"proposed": True, "quantity": 50})
    a, _ = await run(agent, "а есть что-то другое российское для 50 мест?", did)
    assert not a["handoff"] and a["cards"] and "цены нет" not in a["text"]


async def test_reason_the_client_never_gave_is_rejected(tmp_path):
    ctx = ctx_for(W8Catalog(), "да, подготовьте КП")
    ctx.store = type("S", (), {"messages": lambda self, d: [{"role": "user", "masked": "нужен антивирус на 50 ПК"}]})()
    r = await T.run_tool("handoff", {"reason": "дополнительные документы", "code": "documents", "summary": "x"}, ctx)
    assert not r.ok and "не называл" in r.content


async def test_consent_after_analog_answer_builds_kp(tmp_path, speed_on):
    agent, llm = make_agent(tmp_path, [])
    did = await _proposed(agent)
    agent.store.add_message(did, "assistant", "Оба российские. Какой вариант берём?", meta={"cards": []})
    agent.store.update_slots(did, {"selected": "1002"})
    a, _ = await run(agent, "да, подготовьте КП", did)
    assert a["kp_url"] and [c["offer_id"] for c in a["cards"]] == ["1002"] and not llm.seen


# ---------------------------------------------------------------- 6. an exact pick reaches the client

async def test_exact_pick_survives_a_failed_model_call(tmp_path):
    def boom(_):
        raise LLMError("provider down")
    agent, _ = make_agent(tmp_path, [[tool("pick_offer", line_id="mdaemon-ms", quantity=25)], boom])
    a, _ = await run(agent, "MDaemon на 25 пользователей")
    assert [c["offer_id"] for c in a["cards"]] == ["9101"] and not a["handoff"]
    assert "не могу подобрать" not in a["text"]


# ---------------------------------------------------------------- 7. text defects

async def test_third_person_summary_never_reaches_the_client(tmp_path):
    script = [q("Клиенту нужны два варианта защиты почты (50 ящиков) и рабочих мест (50 ПК). Какая у вас почта?")]
    agent, _ = make_agent(tmp_path, script)
    a, _ = await run(agent, "нужна защита почты")
    assert not re.search(r"\bклиент", a["text"], re.I) and a["text"].endswith("?")


async def test_value_buttons_end_with_their_question(tmp_path):
    script = [q("Добрый день! От этого зависит цена.", quick_replies=["до 19", "до 48"])]
    agent, _ = make_agent(tmp_path, script)
    a, _ = await run(agent, "сколько стоит КриптоПро?")
    assert a["text"].rstrip().endswith("?")


def test_abbreviation_before_a_bracket_is_not_split():
    out = compose.clean("Подойдут ключи (Рутокен, eToken и т. п.) и смарт-карты.")
    assert "т). П" not in out and "т. п.)" in out


def test_one_closing_per_reason_and_kp_only_for_tender():
    texts = {k: prompts.HANDOFF_TEXTS[k] for k in ("no_price", "not_in_catalog", "documents", "special_terms", "tender")}
    assert len(set(texts.values())) == 5
    assert [k for k, v in texts.items() if "коммерческое предложение" in v] == ["tender"]
    assert "не могу подобрать" not in prompts.HANDOFF_TEXTS["model_unavailable"]


# ---------------------------------------------------------------- 8. routing

async def test_complaint_goes_to_the_manager_at_once(tmp_path):
    agent, llm = make_agent(tmp_path, [])
    a, d = await run(agent, "отправлял запрос №12345 неделю назад, до сих пор без ответа, по телефону не дозвониться")
    assert a["handoff"] and a["handoff_code"] == "client_request" and "Извините" in a["text"] and "?" not in a["text"]
    row = agent.store.get(d["dialog_id"])
    assert "12345" in (row.get("handoff_summary") or row.get("summary") or "") and not llm.seen


def test_complaint_detector_is_narrow():
    assert policy.is_complaint("уже писал вам, заявка 5555 без ответа")
    assert not policy.is_complaint("нужен антивирус на 50 ПК")
    assert not policy.is_complaint("ключ так и не пришёл после оплаты")


async def test_short_answer_fills_the_slot_on_the_model_path(tmp_path):
    script = [q("Какое количество пользователей?"), q("Понял. Какая у вас почта?")]
    agent, llm = make_agent(tmp_path, script)
    _, d = await run(agent, "нужен антивирус")
    await run(agent, "50, я же писал", d["dialog_id"])
    ctxmsg = llm.seen[-1][1]["content"]
    assert "quantity=50" in ctxmsg


# ---------------------------------------------------------------- 9. КП delivery row

def test_kp_delivery_row_from_feed_and_kb():
    ctx = ctx_for(W8Catalog(), "")
    row = T.kp_delivery(ctx, [{"offer_id": "9101"}])
    assert row.startswith("электронная поставка") and "30 рабочих дней" in row
    assert "уточнит менеджер" not in row


# ---------------------------------------------------------------- 10, 11: card why, widget, manager summary

def test_widget_queue_is_one_line_and_version_bumped():
    js = (ROOT / "web" / "widget.js").read_text(encoding="utf-8")
    assert "pw-queue-line" in js
    import re
    ver = re.search(r'WEB_VERSION = "w(\d+)-', (ROOT / "web" / "index.html").read_text(encoding="utf-8"))
    assert ver and int(ver.group(1)) >= 8  # bumped at wave 8 and after
    assert "российский разработчик" not in (ROOT / "web" / "mock.js").read_text(encoding="utf-8")


def test_summary_open_question_and_reason_once():
    s = T.handoff_summary({}, {}, "клиент просит оператора (кнопка)", "", "да, подготовьте КП", code="client_request",
                          client_msgs=["нужен антивирус на 50 ПК, есть ли российский?", "да, подготовьте КП"])
    assert "есть ли российский" in s and "подготовьте" not in s.split("Открытый вопрос")[1]
    assert s.splitlines()[0].lower().count("клиент просит оператора") == 1


# ---------------------------------------------------------------- 13. strict code-only cards on the real catalog

DB = os.getenv("CATALOG_TEST_DB", str(ROOT / "var" / "catalog.sqlite"))


@pytest.fixture
def real_agent(tmp_path, monkeypatch):
    if not Path(DB).exists():
        pytest.skip("no var/catalog.sqlite")
    monkeypatch.setenv("PREFETCH", "1")
    monkeypatch.setenv("FAST_PATHS", "1")
    from app.catalog.store import Catalog
    from app.kb.kb import KnowledgeBase

    class Dead:
        async def chat(self, *a, **k):
            raise LLMError("down")
    return Agent(llm=Dead(), catalog=Catalog(DB), kb=KnowledgeBase(db_path=tmp_path / "kb.sqlite"),
                 kp_builder=FakeKP(tmp_path / "kp"), store=DialogStore(tmp_path / "d.sqlite"),
                 log_dir=tmp_path / "logs", notifier=TelegramNotifier(None, None))


CODE_ONLY = [  # (request, vendor that every card must have or None, unit group of the client's word or None)
    ("нужен антивирус Kaspersky на 20 компьютеров на год", "Касперск", {"workstation", "device", "node"}),
    ("нужна защита почты на 50 ящиков", None, {"mailbox", "user"}),
    ("Kaspersky Endpoint Security для бизнеса Стандартный на 30 узлов", "Касперск", {"workstation", "device", "node"}),
    ("Dr.Web Комплексная защита + Центр управления на 150 ПК", "Доктор Веб", {"workstation", "device", "node"}),
    ("сколько стоит AnyDesk для 1 администратора, до 60 компьютеров", "AnyDesk", None),
    ("Kaspersky Security для почтовых серверов на 50 ящиков", "Касперск", {"mailbox", "user"}),
    ("нужен MDaemon на 25 пользователей", "MDaemon", {"user", "mailbox"}),
]


@pytest.mark.slow
@pytest.mark.parametrize("msg,vendor,units", CODE_ONLY)
async def test_code_only_cards_are_strict(real_agent, msg, vendor, units):
    a, _ = await run(real_agent, msg)
    ids = [c["offer_id"] for c in a["cards"]]
    assert "63887" not in ids and "130065" not in ids
    offers = [real_agent.catalog.get_offer(i) for i in ids]
    for o in offers:
        assert not vendor or vendor.lower() in o.vendor.lower(), (o.id, o.vendor)
        assert not units or o.unit_kind in units or o.unit_kind == "unknown", (o.id, o.unit_kind)
        assert "additional" not in o.display_name.lower()
    totals = [Decimal(str(c["total"])) for c in a["cards"] if c.get("total")]
    assert not totals or max(totals) <= 10 * min(totals)
    if "администратора" in msg:
        assert all(c.get("quantity") in (None, 1) for c in a["cards"])
    if not ids:
        assert a["handoff"] or "?" in a["text"]


# ---------------------------------------------------------------- 12. eval checks and cases of the jury failures

def test_jury_cases_load_by_record_id_only():
    import yaml
    raw = yaml.safe_load((ROOT / "eval" / "cases" / "jury.yaml").read_text(encoding="utf-8"))
    assert len(raw) == 16 and all(c.get("record") or c.get("first") for c in raw)
    assert all(not c.get("first") for c in raw if c.get("record"))  # no real request text in the repository


def test_new_eval_checks_fail_on_the_observed_behavior():
    from eval.checks import check_dialog
    from tests.test_eval_checks import FEED
    case = {"id": "x", "expect": {"kind": "handoff", "max_card_total": 200000, "offer_quantity": {"4985": 1},
                                  "handoff_code_any": ["client_request"], "no_question_with_handoff": True,
                                  "first_no_question": True}}
    tr = [{"client": "x", "answer": {"text": "Цены нет. Какой срок?", "handoff": True, "handoff_code": "no_price",
                                     "cards": [{"offer_id": "4985", "price": "2813.4", "quantity": 60,
                                                "total": "7600000", "article": "KL4863RAPFS"}], "sources": []}}]
    res = check_dialog(case, tr, FEED, {})
    for k in ("max_card_total", "offer_quantity", "handoff_code", "no_question_with_handoff", "first_no_question"):
        assert res["checks"][k]["ok"] is False, k


async def test_instruction_sentence_gets_no_stray_question_mark(tmp_path):
    one = q("Ключ приходит на почту после оплаты. Напишите менеджеру по адресу из блока «Вопросы по заказу».",
            sources=["kb:delivery"])
    script = [[tool("kb_search", query="ключ не пришёл")], one, one, one]
    agent, _ = make_agent(tmp_path, script)
    a, _ = await run(agent, "ключ не пришёл после оплаты")
    assert "»?" not in a["text"]


def test_server_licence_is_never_times_the_users():
    ctx = ctx_for(W8Catalog(), "нужен Tableau на 10 пользователей")
    off = {"offer_id": "x", "unit_kind": "server", "price_unit": "per_unit"}
    assert T.unit_quantity(ctx, off, 10) == (1, True)


def test_cognate_edition_is_not_absent():
    cat = W8Catalog()
    ctx = ctx_for(cat, "Kaspersky Endpoint Security for Business")
    cat.search_lines = lambda q=None, **kw: [{**_line_hit("kes-std"), "edition_absent": "Business",
                                              "closest": "Kaspersky Endpoint Security для бизнеса Стандартный"}]
    T._catalog_search({"query": "Kaspersky Endpoint Security for Business"}, ctx)
    assert ctx.edition_absent is None and not ctx.absent
