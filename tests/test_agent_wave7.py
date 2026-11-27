"""Wave 7: defects of the simulated jury round (2026-11-26 evening).

1. Code-only (degraded) mode keeps the dialog slots and plays the owner's scenario with no model at all.
5. Small agent defects seen in the browser.
Fakes only, no network. The client texts are paraphrases, not real client chats.
"""
import pytest

from app.agent import prompts
from app.agent.failover import FailoverLLM
from app.agent.llm import LLMError
from app.agent.loop import Agent
from app.agent.memory import DialogStore
from app.agent.notify import TelegramNotifier
from tests.fakes import FakeCatalog, FakeKB, FakeKP, ScriptedLLM, tool
from tests.test_agent_failover import Clock, FakeProvider


@pytest.fixture
def speed_on(monkeypatch):
    monkeypatch.setenv("PREFETCH", "1")
    monkeypatch.setenv("FAST_PATHS", "1")


def dead_chain():
    return FailoverLLM([("openrouter", FakeProvider("c", exc=LLMError("HTTP 402: x"))),
                        ("llamacpp", FakeProvider("l", exc=LLMError("ConnectError: refused")))], clock=Clock())


def make_agent(tmp_path, llm):
    return Agent(llm=llm, catalog=FakeCatalog(), kb=FakeKB(), kp_builder=FakeKP(tmp_path / "kp"),
                 store=DialogStore(tmp_path / "d.sqlite"), log_dir=tmp_path / "logs",
                 notifier=TelegramNotifier(None, None))


async def run(agent, msg, did=None):
    ev = [e async for e in agent.run_turn(did, msg, None)]
    ans = [e.data for e in ev if e.type == "answer"][0]
    done = [e.data for e in ev if e.type == "done"][0]
    return ans, done, ev


OWNER_FIRST = "не знаю, что именно нужно, но хотим защитить почту и файлы на 50 сотрудников"


# ---------------------------------------------------------------- 1. code-only mode keeps the dialog

async def test_code_only_owner_scenario_end_to_end(tmp_path, speed_on):
    agent = make_agent(tmp_path, dead_chain())
    a1, d1, _ = await run(agent, OWNER_FIRST)
    did = d1["dialog_id"]
    assert d1.get("degraded") and a1["handoff"] is False
    assert a1["cards"] == [] and a1["text"].count("?") == 1
    slots = agent.store.get(did)["slots"]
    assert int(slots["quantity"]) == 50 and slots.get("need")
    questions = 1
    answers = {"platform": "Exchange", "license_kind": "новая", "term_months": "на год", "quantity": "50"}
    a = a1
    while not a["cards"]:
        asked = agent.store.get(did)["slots"].get("code_asked", {}).get("slot")
        assert asked in answers, a["text"]
        a, d, _ = await run(agent, answers[asked], did)
        assert d.get("degraded") and a["handoff"] is False
        if not a["cards"]:
            questions += 1
        assert questions <= 3
    slots = agent.store.get(did)["slots"]
    assert int(slots["quantity"]) == 50  # never forgotten
    ids = [c["offer_id"] for c in a["cards"]]
    assert len(ids) == 2 and slots["proposal"] == ids
    assert all(c["quantity"] == 50 for c in a["cards"])
    assert "{{" not in a["text"]

    an, d, _ = await run(agent, "а есть ли российский аналог?", did)
    # wave 8: the analog turn is a code turn on every path (no model call either way)
    assert (d.get("degraded") or d.get("path") == "code_analog") and an["handoff"] is False
    assert an["sources"] and any("reestr" in (s.get("url") or "") for s in an["sources"])
    assert "российск" in an["text"].lower()

    kp, d, _ = await run(agent, "давайте первый вариант", did)
    assert kp["kp_url"] and [c["offer_id"] for c in kp["cards"]] == [ids[0]]
    assert kp["cards"][0]["quantity"] == 50


async def test_short_answer_is_a_slot_not_a_product_search(tmp_path, speed_on):
    agent = make_agent(tmp_path, dead_chain())
    cat = agent.catalog
    real = cat.search_lines

    def search(query=None, **kw):
        if query and "exchange" in query.lower():  # the real feed has «SPAMfighter Exchange Module»
            return [{"line_id": "spam", "title": "SPAMfighter Exchange Module", "vendor": "SPAMfighter",
                     "category_id": 20, "category_path": "Безопасность / Защита почты", "n_offers": 1,
                     "n_priced": 1, "price_min": 1000, "is_russian": False,
                     "default_pick": {"offer_id": "3001"}}]
        return real(query, **kw)
    cat.search_lines = search
    _, d1, _ = await run(agent, OWNER_FIRST)
    did = d1["dialog_id"]
    agent.store.update_slots(did, {"code_asked": {"slot": "platform", "turn": 1}})
    a, d, _ = await run(agent, "Exchange", did)
    # wave 23: with the model down the need guard may show the code's need pair; never the SPAMfighter product card
    assert "3001" not in [c["offer_id"] for c in a["cards"]] and "SPAMfighter" not in a["text"]
    slots = agent.store.get(did)["slots"]
    assert slots["platform"] == "exchange" and int(slots["quantity"]) == 50


async def test_model_question_answered_by_a_number_in_code_mode(tmp_path, speed_on):
    """Turn 1 by the model (it asks the quantity), turn 2 with the model down: «50» fills the quantity slot."""
    llm = ScriptedLLM([{"text": "Сколько пользователей нужно защитить?", "cards": [], "quick_replies": [],
                        "sources": [], "handoff": False}])
    agent = make_agent(tmp_path, llm)
    _, d1, _ = await run(agent, "хотим защитить почту")
    did = d1["dialog_id"]
    agent.llm = dead_chain()
    a, d, _ = await run(agent, "50", did)
    assert d.get("degraded") and a["handoff"] is False
    assert int(agent.store.get(did)["slots"]["quantity"]) == 50


async def test_degraded_handoff_summary_names_need_quantity_and_shown(tmp_path, speed_on):
    agent = make_agent(tmp_path, dead_chain())
    _, d1, _ = await run(agent, OWNER_FIRST)
    did = d1["dialog_id"]
    answers = {"platform": "Exchange", "license_kind": "новая", "term_months": "на год", "quantity": "50"}
    a = {"cards": []}
    for _ in range(4):
        asked = agent.store.get(did)["slots"].get("code_asked", {}).get("slot")
        a, _, _ = await run(agent, answers[asked], did)
        if a["cards"]:
            break
    shown = a["cards"][0]["offer_id"]
    h, d, _ = await run(agent, "расскажите что-нибудь интересное про вашу компанию", did)
    assert h["handoff"] is True and h["handoff_code"] == "model_unavailable"
    assert h["confidence"] == "low"
    row = agent.store.get(did)
    assert row["handoff_code"] == "model_unavailable" and row["confidence"] == "low"
    summ = row["handoff_summary"]
    assert "модель недоступна" in summ.lower()
    assert "50" in summ and row["slots"]["need"] in summ and shown in summ


async def test_checker_fallback_handoff_is_never_high_confidence(tmp_path):
    bad = {"text": "Цена {{price:9999}}", "cards": ["9999"], "quick_replies": [], "sources": [], "handoff": False}
    agent = make_agent(tmp_path, ScriptedLLM([bad] * 8))
    a, _, _ = await run(agent, "сколько стоит что-нибудь")
    if a["handoff"]:
        assert a["confidence"] == "low"


# ---------------------------------------------------------------- 5. small agent defects

async def test_exact_article_card_has_no_unknown_vendor_head(tmp_path):
    llm = ScriptedLLM([[tool("lookup_list", items=[{"code": "KL4863RAQFS"}])],
                       {"text": "Нашёл позицию {{name:1002}}.", "cards": ["1002"], "quick_replies": [],
                        "sources": [], "handoff": False}])
    agent = make_agent(tmp_path, llm)
    agent.catalog.vendor_known = lambda text: None
    a, _, _ = await run(agent, "сколько стоит KL4863RAQFS")
    assert [c["offer_id"] for c in a["cards"]] == ["1002"]
    assert prompts.UNKNOWN_VENDOR_HEAD not in a["text"]


def test_card_sends_the_russian_flag_and_its_source():
    from app.agent.render import render_card
    card = render_card(FakeCatalog(), "1002", {})
    assert card["is_russian"] is True
    assert "2081" in card["russian_source"] and card["russian_url"].startswith("https://reestr")
    assert render_card(FakeCatalog(), "5001", {})["is_russian"] is False


def test_pack_note_is_not_said_twice_in_one_sentence():
    from app.agent import compose
    t = compose.clean("Черновик КП готов: Dr.Web Security Space, пакет на 50 ПК, пакет на 50 пользователей, итого 10 ₽.")
    assert t.count("пакет на 50") == 1 and "итого 10 ₽" in t


async def test_handoff_client_request_needs_the_client_to_ask(tmp_path):
    from app.agent.tools import ToolContext, run_tool
    from app.agent.checker import Seen
    import json
    store = DialogStore(tmp_path / "d.sqlite")
    did = store.create()
    ctx = ToolContext(catalog=FakeCatalog(), kb=FakeKB(), kp_builder=None, store=store, dialog_id=did, seen=Seen(),
                      picks={}, client_text="а есть ли российский аналог?")
    res = await run_tool("handoff", {"code": "client_request"}, ctx)
    assert not res.ok and "клиент не просил оператора" in json.loads(res.content)["error"]
    assert ctx.handoff is None and store.get(did)["status"] == "open"
    ctx2 = ToolContext(catalog=FakeCatalog(), kb=FakeKB(), kp_builder=None, store=store, dialog_id=did, seen=Seen(),
                       picks={}, client_text="позовите живого человека")
    res = await run_tool("handoff", {"code": "client_request", "reason": "просит человека"}, ctx2)
    assert res.ok and ctx2.handoff is not None


async def _two_variants_then_analog(agent, analog_asks: bool):
    did = agent.store.create()
    agent.store.update_slots(did, {"proposed": True, "proposal": ["1002", "2001"], "quantity": 50})
    agent.store.add_message(did, "user", "антивирус на 50", masked="антивирус на 50")
    agent.store.add_message(did, "assistant", "Два варианта.", meta={"cards": ["1002", "2001"]})
    agent.store.add_message(did, "user", "а есть российский аналог?", masked="а есть российский аналог?")
    text = "Вот аналоги. Какой вариант берём?" if analog_asks else "Вот аналоги."
    agent.store.add_message(did, "assistant", text, meta={"cards": ["6001", "2002"]})
    agent.store.update_slots(did, {"side_offers": ["6001", "2002"]})
    return did


@pytest.mark.parametrize("asks,expected", [(True, "2002"), (False, "2001")])
async def test_ordinal_after_an_analog_answer(tmp_path, asks, expected):
    agent = make_agent(tmp_path, ScriptedLLM([]))
    did = await _two_variants_then_analog(agent, asks)
    a, _, _ = await run(agent, "второй", did)
    assert a["kp_url"] or a["cards"]
    assert [c["offer_id"] for c in a["cards"]] == [expected]


# ---------------------------------------------------------------- 16. the text never contradicts a priced card

async def test_text_saying_no_price_next_to_a_priced_card_is_rewritten(tmp_path):
    llm = ScriptedLLM([[tool("price_offer", offer_id="2002", quantity=50)],
                       {"text": "Цены на {{name:2002}} на сайте нет, купить его сейчас нельзя.", "cards": ["2002"],
                        "quick_replies": [], "sources": [], "handoff": False}])
    agent = make_agent(tmp_path, llm)
    a, _, _ = await run(agent, "Dr.Web Security Space на 50 пользователей, сколько стоит?")
    assert [c["offer_id"] for c in a["cards"]] == ["2002"] and a["cards"][0]["price"]
    low = a["text"].lower()
    assert "цены" not in low or "нет" not in low
    assert "нельзя" not in low and a["text"].strip()
    assert a["handoff"] is False


async def test_text_saying_no_vendor_above_a_correct_card_is_rewritten(tmp_path):
    llm = ScriptedLLM([[tool("lookup_list", items=[{"code": "KL4863RAQFS", "quantity": 50}])],
                       {"text": "Такого вендора в каталоге нет. Нашёл {{name:1002}}.", "cards": ["1002"],
                        "quick_replies": [], "sources": [], "handoff": False}])
    agent = make_agent(tmp_path, llm)
    a, _, _ = await run(agent, "KL4863RAQFS на 50 узлов")
    assert [c["offer_id"] for c in a["cards"]] == ["1002"]
    assert "нет" not in a["text"].lower() and a["text"].strip()


# ---------------------------------------------------------------- 18. «реестр» only with a registry number

def test_russian_label_needs_a_registry_number():
    from app.agent.tools import russian_label
    vendor_only = {"is_russian": True, "russian_source": "Kaspersky — российский разработчик (перечень поставщика; "
                                                          "проверка в реестре российского ПО)"}
    assert "реестр" not in russian_label(vendor_only) and "российский вендор" in russian_label(vendor_only)
    assert "№ 4250" in russian_label({"is_russian": True, "registry_number": "4250"})
    assert "№ 77" in russian_label({"is_russian": True, "russian_registry_no": "77"})
    assert "№ 12" in russian_label({"is_russian": True, "russian_source": "Запись № 12 в реестре российского ПО"})


def test_card_mark_without_a_number_says_vendor_not_registry():
    from app.agent.render import render_card
    cat = FakeCatalog()
    cat.get_line = lambda lid: {"line_id": lid, "title": "KES", "vendor": "Kaspersky", "is_russian": True,
                                "russian_source": "Kaspersky — российский разработчик (проверка в реестре)",
                                "russian_url": "https://reestr.digital.gov.ru/reestr/?PROD_NAME=x"}
    card = render_card(cat, "1002", {})
    assert card["is_russian"] is True and "реестр" not in card["russian_source"]
    assert card.get("registry_number") is None


async def test_model_text_about_the_registry_is_fixed_without_a_number(tmp_path):
    llm = ScriptedLLM([[tool("find_analogs", line_id="kes-std", russian_only=True)],
                       {"text": "Dr.Web Desktop Security Suite есть в реестре российского ПО.",
                        "cards": [], "quick_replies": [], "sources": ["ru:drweb-dss"], "handoff": False}])
    agent = make_agent(tmp_path, llm)
    import tests.fakes as F
    old = dict(F.LINES["drweb-dss"])
    F.LINES["drweb-dss"].update({"russian_source": "Доктор Веб — российский разработчик", "russian_url": None})
    try:
        a, _, _ = await run(agent, "есть российский аналог Kaspersky Endpoint Security?")
    finally:
        F.LINES["drweb-dss"].clear()
        F.LINES["drweb-dss"].update(old)
    assert "реестр" not in a["text"].lower(), a["sources"]
    assert all("реестр" not in (s.get("title") or "").lower() for s in a["sources"])


# ---------------------------------------------------------------- 17. the over-band reason from real numbers

def _ctx(tmp_path):
    from app.agent.checker import Seen
    from app.agent.tools import ToolContext
    store = DialogStore(tmp_path / "d.sqlite")
    return ToolContext(catalog=FakeCatalog(), kb=FakeKB(), kp_builder=None, store=store, dialog_id=store.create(),
                       seen=Seen(), picks={}, client_text="пакет на 50 ПК")


def test_a_pack_that_covers_the_quantity_is_never_over_band(tmp_path):
    from app.agent.tools import _priced_view
    ctx = _ctx(tmp_path)
    pack = {"offer_id": "2002", "display_name": "Dr.Web, пакет на 50", "price": 80818.4, "price_unit": "per_pack",
            "band_from": 1, "band_to": 50, "pack_size": 50, "line_id": "drweb-pack"}
    pr = {"status": "quantity_out_of_band", "offer": pack, "quantity": 50, "nearest": {"band": ["до 10"]}}
    _priced_view(pr, ctx)
    assert ctx.over_band is None


def test_over_band_reason_uses_the_catalog_max(tmp_path):
    from app.agent.tools import _priced_view
    ctx = _ctx(tmp_path)
    off = {"offer_id": "1002", "display_name": "KES 50-99", "price": 2650, "price_unit": "per_unit",
           "band_from": 50, "band_to": 99, "line_id": "kes-std"}
    pr = {"status": "quantity_out_of_band", "offer": off, "quantity": 500,
          "nearest": {"band": ["до 10"], "max_quantity": [249]}}
    data = _priced_view(pr, ctx)
    assert ctx.over_band == {"quantity": 500, "max": 249}
    assert "249" in data["hint"] and "до 10" not in data["hint"]


# ---------------------------------------------------------------- 20. not in the catalog: products of the same class

async def test_outside_product_gets_same_class_cards_and_the_operator(tmp_path):
    from types import SimpleNamespace
    from tests.fakes import _line_hit
    llm = ScriptedLLM([[tool("catalog_search", query="Tableau")],
                       {"text": "Tableau в каталоге нет.", "cards": [], "quick_replies": [], "sources": [],
                        "handoff": True, "handoff_code": "not_in_catalog"}])
    agent = make_agent(tmp_path, llm)
    hits = [{**_line_hit("kiber"), "why": "того же класса"}, {**_line_hit("acronis"), "why": "того же класса"}]
    agent.catalog.outside_class = lambda text: SimpleNamespace(product="Tableau", class_id="backup", lines=hits,
                                                               note="не аналог, а продукты того же класса")
    a, _, _ = await run(agent, "нужен Tableau на 10 пользователей")
    # wave 12 (R04b item 5, the owner's rule): an outside vendor goes to the manager; class-mates as a side option
    assert a["handoff"] is True and a["handoff_code"] == "not_in_catalog"
    assert [c["offer_id"] for c in a["cards"]] == ["6001", "5001"]
    assert "не аналог, а продукты того же класса" in a["text"] and a["text"].startswith("«Tableau» в каталоге")
    assert "подготовит КП" in a["text"]


async def test_outside_hook_is_optional(tmp_path):
    llm = ScriptedLLM([[tool("catalog_search", query="Tableau")],
                       {"text": "Tableau в каталоге нет.", "cards": [], "quick_replies": [], "sources": [],
                        "handoff": True, "handoff_code": "not_in_catalog"}])
    agent = make_agent(tmp_path, llm)
    a, _, _ = await run(agent, "нужен Tableau на 10 пользователей")
    assert a["cards"] == []


# ---------------------------------------------------------------- 9. code path: only the named line, the client's term

async def test_degraded_shows_only_the_named_line_and_keeps_the_term(tmp_path, speed_on):
    from tests.fakes import _line_hit
    agent = make_agent(tmp_path, dead_chain())
    real = agent.catalog.search_lines

    def search(query=None, **kw):
        if query and "mdaemon" in query.lower():  # the real search also returns other lines with a priced default
            other = {**_line_hit("kiber"), "default_pick": {"offer_id": "6001"}, "title": "PRO32 Total Security"}
            return [other, _line_hit("mdaemon")]
        return real(query, **kw)
    agent.catalog.search_lines = search
    a, d, _ = await run(agent, "нужен MDaemon на 1 год на 50 пользователей")
    assert d.get("degraded")
    assert "6001" not in [c["offer_id"] for c in a["cards"]]
    assert all(c["offer_id"] in ("4001", "4002") for c in a["cards"])
    assert not any(c["offer_id"] == "4002" for c in a["cards"])  # 4002 is perpetual, the client asked 1 year
    assert "MDaemon" in a["text"] and "Позвать оператора" in a["quick_replies"]


# ---------------------------------------------------------------- 10. never guess the vendor from a product word

async def test_vendor_is_not_guessed_from_a_generic_word(tmp_path):
    from types import SimpleNamespace
    llm = ScriptedLLM([[tool("catalog_search", query="Veeam Backup")],
                       {"text": "Veeam Backup в каталоге нет.", "cards": [], "quick_replies": [], "sources": [],
                        "handoff": True, "handoff_code": "not_in_catalog"}])
    agent = make_agent(tmp_path, llm)
    agent.catalog.vendor_known = lambda text: SimpleNamespace(vendor="BackupSolutions", matched="backup",
                                                              n_offers=3, n_priced=3, n_lines=1)
    a, _, _ = await run(agent, "нужен Veeam Backup на 10 серверов")
    assert "BackupSolutions" not in a["text"] and "вендора" not in a["text"]
    assert "Veeam" in a["text"] and "нет" in a["text"]
    assert "Позвать оператора" in a["quick_replies"] or a["handoff"]


async def test_vendor_is_named_when_the_client_named_it(tmp_path):
    from types import SimpleNamespace
    llm = ScriptedLLM([[tool("catalog_search", query="Kaspersky NeuroShield")],
                       {"text": "Kaspersky NeuroShield в каталоге нет.", "cards": [], "quick_replies": [],
                        "sources": [], "handoff": True, "handoff_code": "not_in_catalog"}])
    agent = make_agent(tmp_path, llm)
    agent.catalog.vendor_known = lambda text: SimpleNamespace(vendor="Kaspersky", matched="kaspersky",
                                                              n_offers=3, n_priced=3, n_lines=1)
    a, _, _ = await run(agent, "нужен Kaspersky NeuroShield")
    assert "Kaspersky" in a["text"] and "такого продукта нет" in a["text"]


# ---------------------------------------------------------------- 11. the text names the products of its cards

async def test_text_naming_another_seen_product_is_rewritten_from_the_cards(tmp_path):
    llm = ScriptedLLM([[tool("catalog_search", query="Dr.Web", quantity=50)],
                       [tool("pick_offer", line_id="drweb-dss", quantity=50)],
                       {"text": "Подходит Dr.Web Security Space на 50 ПК.", "cards": ["2001"], "quick_replies": [],
                        "sources": [], "handoff": False}])
    agent = make_agent(tmp_path, llm)
    a, _, _ = await run(agent, "Dr.Web на 50 ПК")
    assert [c["offer_id"] for c in a["cards"]] == ["2001"]
    assert "Space" not in a["text"] and "Desktop Security Suite" in a["text"]


async def test_no_stray_discount_line_without_a_discount_ask(tmp_path):
    llm = ScriptedLLM([[tool("pick_offer", line_id="kes-std", quantity=50, slots={"license_kind": "new"})],
                       {"text": "Подходит {{name:1002}}. Скидку больше 5 % согласует менеджер.", "cards": ["1002"],
                        "quick_replies": [], "sources": [], "handoff": False}])
    agent = make_agent(tmp_path, llm)
    a, _, _ = await run(agent, "KES стандартный на 50 узлов")
    assert "скидк" not in a["text"].lower()


async def test_a_handoff_answer_asks_no_question(tmp_path):
    llm = ScriptedLLM([[tool("pick_offer", line_id="mdaemon", quantity=50, slots={"edition": "Pro"})],
                       {"text": "Цена этой позиции по запросу. Сколько ящиков вам нужно?", "cards": ["4001"],
                        "quick_replies": [], "sources": [], "handoff": True, "handoff_code": "no_price"}])
    agent = make_agent(tmp_path, llm)
    a, _, _ = await run(agent, "MDaemon Pro на 50 пользователей")
    assert a["handoff"] is True and "?" not in a["text"]


# ---------------------------------------------------------------- 12. budget and a mail analog

async def test_card_over_the_stated_budget_is_said_with_the_difference(tmp_path):
    llm = ScriptedLLM([[tool("pick_offer", line_id="kes-std", quantity=50, slots={"license_kind": "new"})],
                       {"text": "Подходит {{name:1002}}.", "cards": ["1002"], "quick_replies": [], "sources": [],
                        "handoff": False}])
    agent = make_agent(tmp_path, llm)
    a, _, _ = await run(agent, "антивирус KES стандартный на 50 узлов, бюджет 100 000 рублей")
    assert [c["offer_id"] for c in a["cards"]] == ["1002"]
    # wave 11: one short line with no computed difference (the eval counted «на 32 500 ₽» as a made-up number, and a
    # line with the card name was deduped against the model's sentence): the old wording is stale
    assert "Эта сумма выше вашего бюджета." in a["text"]


def test_budget_is_read_from_the_client_words():
    from app.agent.codeflow import client_facts
    assert client_facts("бюджет 100 000 рублей")["budget"] == 100000
    assert client_facts("в пределах 150 тыс. руб")["budget"] == 150000
    assert client_facts("до 200к")["budget"] == 200000
    assert "budget" not in client_facts("на 50 сотрудников на 1 год")


async def test_mail_need_analog_must_cover_mail(tmp_path):
    from app.agent.checker import Seen
    from app.agent.tools import ToolContext, run_tool
    from tests.fakes import _line_hit
    import json
    store = DialogStore(tmp_path / "d.sqlite")
    cat = FakeCatalog()
    cat.analogs = lambda line_id, russian_only=False, limit=5, **kw: [_line_hit("drweb-dss"), _line_hit("ksms")]
    ctx = ToolContext(catalog=cat, kb=FakeKB(), kp_builder=None, store=store, dialog_id=store.create(), seen=Seen(),
                      picks={}, client_text="нужна защита почты, есть российский аналог MDaemon?")
    res = await run_tool("find_analogs", {"line_id": "mdaemon", "russian_only": True}, ctx)
    ids = [ln["line_id"] for ln in json.loads(res.content)["lines"]]
    assert ids == ["ksms"]


# ---------------------------------------------------------------- 13. more personal data masks (paraphrased samples)

@pytest.mark.parametrize("text,secret", [
    ("паспорт 45 10 123456, выдан ОВД", "123456"),
    ("серия и номер 4510 123456", "123456"),
    ("Паспорт: 4510 № 123456", "123456"),
    ("доставка: г. Москва, ул. Ленина, д. 5, кв. 12", "Ленина"),
    ("адрес 123456, г. Казань, проспект Победы, дом 10, офис 3", "Победы"),
    ("пишите на ivanov собака mail точка ru", "ivanov"),
    ("my mail is ivanov at mail dot ru", "ivanov"),
    ("почта petrov(at)yandex(dot)ru", "petrov"),
])
def test_more_pii_is_masked(text, secret):
    from app.agent.pii import mask_pii
    assert secret not in mask_pii(text)


@pytest.mark.parametrize("text", ["Kaspersky Endpoint Security на 50 ПК", "Dr.Web Security Space на 1 год",
                                  "MDaemon Messaging Server, 50 пользователей", "Р7-Офис Профессиональный на 30 мест",
                                  "сервер на Linux, почта на Exchange 2019"])
def test_product_names_stay(text):
    from app.agent.pii import mask_pii
    assert mask_pii(text) == text
