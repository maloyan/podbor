"""Wave 28: the first proposal of a need dialog comes from the code (need_variants), whatever cards or hand-off the model
produced on the slot answer turn. The client's own mail server («Microsoft Exchange 2019», «Postfix») is
infrastructure, never a card and never a reason for a no-price hand-off. A budget orders the pair and marks a card
above it. Real feed data (var/catalog.sqlite). Client phrases are paraphrases, not real client chats."""
from __future__ import annotations

from pathlib import Path

import pytest

DB = Path(__file__).resolve().parent.parent / "var" / "catalog.sqlite"
real = pytest.mark.skipif(not DB.exists(), reason="needs var/catalog.sqlite")

FIRST = "не знаю, что нужно, но хотим защитить почту и файлы на 50 сотрудников"
EXCH = "Сервер почты у нас свой, Microsoft Exchange 2019, рабочие места на Windows, новая лицензия на год"
POSTFIX = "Почтовый сервер свой, на Linux (Postfix), рабочие места на Windows, бюджет до 150 тысяч"
NEED = ("need_variants", {"category_ids": [650, 687, 3656], "quantity": 50})
PAIR_TEXT = ("Два варианта защиты на 50 рабочих мест: {{name:229556}} закрывает почту и файлы, "
             "{{name:5066}} защищает каждый узел. Какой вариант вам подходит?")
PAIR_ANSWER = {"text": PAIR_TEXT, "cards": ["229556", "5066"], "quick_replies": [],
               "sources": ["offer:229556", "offer:5066"], "handoff": False, "confidence": "high"}


@pytest.fixture(autouse=True)
def _stand_paths(monkeypatch):
    """The stand's setting: prefetch by code and fast paths on (the no-price fast path of wording A runs there)."""
    monkeypatch.setenv("PREFETCH", "1")
    monkeypatch.setenv("FAST_PATHS", "1")


@pytest.fixture(scope="module")
def cat():
    from app.catalog.store import Catalog

    return Catalog(str(DB))


def _agent(cat, tmp_path, script):
    from app.agent.loop import Agent
    from app.agent.memory import DialogStore
    from tests.fakes import FakeKB, FakeKP, ScriptedLLM

    return Agent(llm=ScriptedLLM(script), catalog=cat, kb=FakeKB(), kp_builder=FakeKP(tmp_path / "kp"),
                 store=DialogStore(tmp_path / "d.sqlite"), log_dir=tmp_path / "logs")


async def _run(agent, msgs):
    did, out = None, []
    for m in msgs:
        ev = [e async for e in agent.run_turn(did, m, None)]
        did = [e.data for e in ev if e.type == "done"][0]["dialog_id"]
        out.append([e.data for e in ev if e.type == "answer"][0])
    return did, out


def _assert_pair(ans, row):
    cards = {c["offer_id"]: c for c in ans["cards"]}
    assert [c["offer_id"] for c in ans["cards"]] == ["229556", "5066"], ans
    assert cards["229556"]["quantity"] == 1 and float(cards["229556"]["total"]) == pytest.approx(80818.40)
    assert cards["5066"]["quantity"] == 50 and float(cards["5066"]["total"]) == pytest.approx(384570)
    assert ans["handoff"] is False, ans
    assert "нет в каталоге" not in ans["text"].lower() and "цена по запросу" not in ans["text"].lower()
    assert row["status"] != "handoff"


@real
async def test_own_exchange_no_price_handoff_gets_the_code_pair(cat, tmp_path):
    no_price = {"text": "Microsoft Exchange Server 2019 есть в каталоге, цена по запросу. Передал менеджеру.",
                "cards": [], "quick_replies": [], "sources": [], "handoff": True}
    agent = _agent(cat, tmp_path, [[NEED], [("catalog_search", {"query": "Exchange 2019"})],
                                   [("handoff", {"reason": "нет цены: Microsoft Exchange 2019", "code": "no_price"})],
                                   no_price, no_price, no_price])
    did, (a1, a2) = await _run(agent, [FIRST, EXCH])
    assert not a1["cards"] and "?" in a1["text"]
    _assert_pair(a2, agent.store.get(did))
    assert "Exchange" not in " ".join(c["name"] for c in a2["cards"])


@real
async def test_postfix_budget_model_scanner_card_is_replaced(cat, tmp_path):
    scanner = {"text": "Подойдёт {{name:486991}}. Postfix в каталоге нет.", "cards": ["486991"],
               "quick_replies": [], "sources": ["offer:486991"], "handoff": False, "confidence": "medium"}
    agent = _agent(cat, tmp_path, [[NEED], [("price_offer", {"offer_id": "486991", "quantity": 50})],
                                   scanner, scanner, scanner])
    did, (_, a2) = await _run(agent, [FIRST, POSTFIX])
    _assert_pair(a2, agent.store.get(did))
    assert "486991" not in [c["offer_id"] for c in a2["cards"]]
    cards = {c["offer_id"]: c for c in a2["cards"]}
    assert "выше бюджета" not in cards["229556"]["why"]
    assert "выше бюджета 150 000 ₽" in cards["5066"]["why"], cards["5066"]["why"]
    assert "Такого вендора" not in a2["text"] and "486991" not in a2["text"]


@real
async def test_repeated_infra_question_gets_the_code_pair(cat, tmp_path):
    ask = {"text": "Почта у вас на своём сервере или в облаке?", "cards": [], "quick_replies": [], "sources": [],
           "handoff": False, "confidence": "medium"}
    agent = _agent(cat, tmp_path, [[NEED], ask, ask, ask])
    did, (_, a2) = await _run(agent, [FIRST, POSTFIX])
    _assert_pair(a2, agent.store.get(did))


@real
async def test_model_right_pair_and_text_are_kept(cat, tmp_path, monkeypatch):
    monkeypatch.setenv("FAST_PATHS", "0")  # the model answers the turn (no no-price fast path before it)
    agent = _agent(cat, tmp_path, [[NEED], [NEED], dict(PAIR_ANSWER), dict(PAIR_ANSWER)])
    did, (_, a2) = await _run(agent, [FIRST, EXCH])
    _assert_pair(a2, agent.store.get(did))
    assert "защищает каждый узел" in a2["text"], a2["text"]


@real
async def test_named_product_to_buy_is_not_forced(cat, tmp_path):
    md = {"text": "MDaemon на 25 пользователей: {{name:19577}}.", "cards": ["19577"], "quick_replies": [],
          "sources": ["offer:19577"], "handoff": False, "confidence": "high"}
    agent = _agent(cat, tmp_path, [[NEED], [("price_offer", {"offer_id": "19577", "quantity": 25})], md, md, md])
    _, (_, a2) = await _run(agent, [FIRST, "нужен MDaemon Standard на 25 пользователей"])
    ids = [c["offer_id"] for c in a2["cards"]]
    assert ids != ["229556", "5066"], a2


@real
async def test_product_dialog_slot_answer_is_untouched(cat, tmp_path):
    from app.agent.loop import Agent

    agent = _agent(cat, tmp_path, [])
    called = []
    orig = Agent._need_first_cards

    def spy(self, ctx, dialog, masked, answer, state):
        r = orig(self, ctx, dialog, masked, answer, state)
        called.append((masked, r, state.get("need_first")))
        return r

    agent._need_first_cards = spy.__get__(agent)
    ask = {"text": "Сколько пользователей нужно?", "cards": [], "quick_replies": [], "sources": [], "handoff": False}
    agent.llm.script.extend([ask] * 8)
    await _run(agent, ["нужен MDaemon Standard", "25 пользователей на год"])
    assert all(r is None and not nf for _, r, nf in called), called


@real
async def test_operator_ask_keeps_the_handoff(cat, tmp_path):
    agent = _agent(cat, tmp_path, [[NEED], [("handoff", {"reason": "клиент просит менеджера", "code": "client_request"})],
                                   {"text": "Передал запрос менеджеру.", "cards": [], "quick_replies": [],
                                    "sources": [], "handoff": True}] * 1 + [
        {"text": "Передал запрос менеджеру.", "cards": [], "quick_replies": [], "sources": [], "handoff": True}] * 3)
    did, (_, a2) = await _run(agent, [FIRST, "соедините с менеджером, у нас Exchange 2019 и 50 рабочих мест"])
    assert a2["handoff"] is True and not a2["cards"], a2


@real
async def test_after_a_proposal_the_rule_is_off(cat, tmp_path):
    other = {"text": "Для почтового сервера: {{name:3846}}.", "cards": ["3846"], "quick_replies": [],
             "sources": ["offer:3846"], "handoff": False, "confidence": "high"}
    agent = _agent(cat, tmp_path, [[NEED], [NEED], dict(PAIR_ANSWER),
                                   [("price_offer", {"offer_id": "3846", "quantity": 1})], other, other, other])
    _, (_, a2, a3) = await _run(agent, [FIRST, EXCH, "Почтовый сервер у нас свой, Exchange 2019, 1 сервер"])
    assert [c["offer_id"] for c in a2["cards"]] == ["229556", "5066"]
    assert [c["offer_id"] for c in a3["cards"]] != ["229556", "5066"], a3


@real
async def test_no_priced_variant_keeps_the_old_behaviour(cat, tmp_path, monkeypatch):
    import app.agent.tools as tools

    def no_pair(a, ctx):
        return {"variants": []}, "0 вариантов"

    monkeypatch.setattr(tools, "_need_variants", no_pair)
    scanner = {"text": "Подойдёт {{name:486991}}.", "cards": ["486991"], "quick_replies": [],
               "sources": ["offer:486991"], "handoff": False, "confidence": "medium"}
    agent = _agent(cat, tmp_path, [[NEED], [("price_offer", {"offer_id": "486991", "quantity": 50})],
                                   scanner, scanner, scanner])
    _, (_, a2) = await _run(agent, [FIRST, POSTFIX])
    assert [c["offer_id"] for c in a2["cards"]] == ["486991"], a2


def _card(oid, text):
    return {"text": text.format(o=oid), "cards": [oid], "quick_replies": [], "sources": [f"offer:{oid}"],
            "handoff": False, "confidence": "high"}


async def _run_page(agent, msgs, page):
    did, out = None, []
    for m in msgs:
        ev = [e async for e in agent.run_turn(did, m, page if did is None else None)]
        did = [e.data for e in ev if e.type == "done"][0]["dialog_id"]
        out.append([e.data for e in ev if e.type == "answer"][0])
    return did, out


ASK = {"text": "Сколько рабочих мест нужно и на какой срок?", "cards": [], "quick_replies": [], "sources": [],
       "handoff": False, "confidence": "medium"}


@real
@pytest.mark.parametrize("page,first,second,oid,qty", [
    # r-102952: a price question on the AnyDesk page, then the count: the model's AnyDesk card stays
    ("https://store.softline.ru/anydesk/anydesk-standard-402267/", "Здравствуйте, сколько стоит лицензия?",
     "три сотрудника, три компьютера, на год", "402267", 1),
    # r-102713: a school names Kaspersky, then the count and the OS: the model's KES card stays
    ("https://store.softline.ru/", "Для школы нужна защита компьютеров Касперским, что посоветуете?",
     "10 компьютеров Windows, лицензия на год", "4901", 10),
    # r-101912: КриптоПро named in turn 1, then «на рабочие места»: the model's card stays
    ("https://store.softline.ru/", "Нужно 19 лицензий КриптоПро CSP 5.0, бессрочно",
     "на рабочие места, 19 компьютеров Windows", "410137", 19),
])
async def test_product_dialogs_are_not_need_dialogs(cat, tmp_path, page, first, second, oid, qty):
    card = _card(oid, "Подобрал {{{{name:{o}}}}}.")
    agent = _agent(cat, tmp_path, [ASK, ASK, [("price_offer", {"offer_id": oid, "quantity": qty})],
                                   card, card, card])
    did, (_, a2) = await _run_page(agent, [first, second], page)
    assert not agent.store.get(did)["slots"].get("need_dialog")
    assert "229556" not in [c["offer_id"] for c in a2["cards"]], a2


@real
async def test_owner_first_turn_sets_the_flag(cat, tmp_path):
    agent = _agent(cat, tmp_path, [[NEED], ASK, ASK])
    did, _ = await _run(agent, [FIRST])
    assert agent.store.get(did)["slots"].get("need_dialog") is True


def _say(text):
    return {"text": text, "cards": [], "quick_replies": [], "sources": [], "handoff": False, "confidence": "medium"}


@real
@pytest.mark.parametrize("plan", ["Нужно уточнить инфраструктуру одним сообщением (до 3 вопросов).",
                                  "Количество назвал. Нужно одним сообщением выяснить инфраструктуру."])
async def test_plan_text_on_turn_one_gets_the_code_question(cat, tmp_path, plan):
    agent = _agent(cat, tmp_path, [_say(plan)] * 4)
    did, (a1,) = await _run(agent, [FIRST])
    assert a1["text"].rstrip().endswith("?") and not a1["cards"] and a1["handoff"] is False, a1
    assert "почтовый сервер" in a1["text"] and "ОС" in a1["text"]
    assert "Нужно уточнить" not in a1["text"] and "Количество назвал" not in a1["text"]


@real
async def test_proper_question_on_turn_one_is_kept(cat, tmp_path):
    q = "Какая у вас почта: свой сервер Exchange или облако, и какая ОС на компьютерах?"
    agent = _agent(cat, tmp_path, [_say(q)] * 4)
    _, (a1,) = await _run(agent, [FIRST])
    assert a1["text"] == q, a1


@real
async def test_statement_in_a_product_dialog_is_untouched(cat, tmp_path):
    s = "Касперский для школы есть в каталоге в академической версии."
    agent = _agent(cat, tmp_path, [_say(s)] * 4)
    did, (a1,) = await _run(agent, ["Для школы нужна защита компьютеров Касперским"])
    assert not agent.store.get(did)["slots"].get("need_dialog")
    assert "Чтобы подобрать точно, уточню" not in a1["text"], a1


def test_budget_order():
    from app.agent.loop import budget_order

    totals = {"a": 200000, "b": 90000}
    assert budget_order(["a", "b"], totals, 150000) == ["b", "a"]
    assert budget_order(["a", "b"], totals, None) == ["a", "b"]
    assert budget_order(["a", "b"], totals, 50000) == ["a", "b"]  # both above: the code's order stays


def test_own_infra_words():
    from app.agent.loop import own_infra

    assert own_infra(EXCH) and own_infra(POSTFIX)
    assert not own_infra("нужен MDaemon Standard на 25 пользователей")
