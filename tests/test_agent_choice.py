"""The client picks a variant: «первый / второй вариант», «давайте аналог», «да, оформляйте» resolve by code and go
straight to the КП draft (no model call). A bare amount is not an answer text: the checker rejects it and the code
repair writes a sentence with server placeholders.

The scene is the customer's own check scenario, paraphrased: 2 variants, then an analog question with one more card,
then the client takes «the first variant». Scripted fake model, no network."""
import json

import pytest

from app.agent import choice
from app.agent.checker import NOT_SENTENCE_ERR, Seen, check_answer
from app.agent.loop import Agent
from app.agent.memory import DialogStore
from app.agent.notify import TelegramNotifier
from app.agent.repair import repair
from tests.fakes import OFFERS, FakeCatalog, FakeKB, FakeKP, ScriptedLLM, tool


def make_agent(tmp_path, script=None):
    llm = ScriptedLLM(list(script or []))
    kp = FakeKP(tmp_path / "kp")
    agent = Agent(llm=llm, catalog=FakeCatalog(), kb=FakeKB(), kp_builder=kp,
                  store=DialogStore(tmp_path / "d.sqlite"), log_dir=tmp_path / "logs",
                  notifier=TelegramNotifier(None, None))
    return agent, llm, kp


async def collect(agent, did, msg):
    return [e async for e in agent.run_turn(did, msg, None)]


def answer(ev):
    return [e.data for e in ev if e.type == "answer"][0]


def done(ev):
    return [e.data for e in ev if e.type == "done"][0]


def _pick(oid, qty):
    o = OFFERS[oid]
    if o["price_unit"] == "per_pack":
        return {"quantity": 1, "unit_price": str(o["price"]), "total": str(o["price"]), "covers": o["band_to"],
                "unit": "per_pack", "name": o["display_name"]}
    return {"quantity": qty, "unit_price": str(o["price"]), "total": str(o["price"] * qty), "covers": qty,
            "unit": "per_unit", "name": o["display_name"]}


def seed(agent, slots, picks=(), last_cards=(), qty=50, did="d1"):
    """A dialog after a proposal: slots, priced picks, seen offers and one agent message with cards."""
    st = agent.store
    st.create(did)
    st.add_message(did, "user", "хотим защитить почту и файлы на 50 сотрудников", masked="хотим защитить почту "
                   "и файлы на 50 сотрудников")
    st.add_message(did, "assistant", "Два варианта ниже. Какой ближе?", meta={"cards": list(last_cards)})
    st.update_slots(did, {"quantity": qty, "proposed": True, **slots})
    st.save_picks(did, {oid: _pick(oid, qty) for oid in picks})
    seen = Seen()
    for oid in set(picks) | set(last_cards) | set(slots.get("proposal") or []) | set(slots.get("side_offers") or []):
        seen.add_offer(oid, name=OFFERS[oid]["display_name"], article=OFFERS[oid]["article"])
    st.save_seen(did, seen)
    return did


# the customer's scene: proposal = Dr.Web pack (2002) and KES (1002); the analog answer showed one card (3001)
SCENE = {"proposal": ["2002", "1002"], "side_offers": ["3001"], "chosen_offers": ["3001"]}
PICKS = ("2002", "1002", "3001")


# ---------------------------------------------------------------- parsing

@pytest.mark.parametrize("text,n", [
    ("давайте первый вариант", 1), ("подходит, давайте первый вариант", 1), ("берём первый", 1), ("второй", 2),
    ("вариант 2", 2), ("первый подойдёт", 1), ("оформляйте первый", 1), ("the first one", 1),
    ("Давайте второй.", 2), ("вариант №1", 1), ("2-й вариант", 2),
])
def test_ordinal_is_parsed(text, n):
    assert choice.parse_ordinal(text) == n


@pytest.mark.parametrize("text", [
    "а есть ли российский аналог?", "мы в первый раз покупаем антивирус, что посоветуете", "а первый вариант российский?",
    "нужно на первый год, потом продлим", "50", "давайте КП", "а чем первый отличается от второго?",
])
def test_not_an_ordinal(text):
    assert choice.parse_ordinal(text) is None


@pytest.mark.parametrize("text,yes", [
    ("да, подходит, оформляйте", True), ("согласен", True), ("давайте КП", True), ("Да, оформите КП.", True),
    ("ок, берём", True), ("не подходит", False), ("а сколько стоит?", False), ("нет", False),
])
def test_consent(text, yes):
    assert choice.is_consent(text) is yes


# ---------------------------------------------------------------- the ordinal goes to the proposal, not the analog

@pytest.mark.parametrize("msg,oid", [
    ("давайте первый вариант", "2002"), ("подходит, давайте первый вариант", "2002"), ("берём первый", "2002"),
    ("второй", "1002"), ("вариант 2", "1002"), ("первый подойдёт", "2002"), ("оформляйте первый", "2002"),
    ("the first one", "2002"),
])
async def test_ordinal_resolves_to_proposal_and_builds_kp(tmp_path, msg, oid):
    agent, llm, kp = make_agent(tmp_path)
    did = seed(agent, SCENE, PICKS, last_cards=["3001"])
    ev = await collect(agent, did, msg)
    ans = answer(ev)
    assert llm.seen == [], "no model call on a resolved choice"
    assert ans["kp_url"] and ans["kp_url"].startswith("/kp/")
    assert [c["offer_id"] for c in ans["cards"]] == [oid]
    assert [r["offer_id"] for r in kp.calls[0]["items"]] == [oid]
    row = kp.calls[0]["items"][0]
    assert row["quantity"] == 1 if OFFERS[oid]["price_unit"] == "per_pack" else row["quantity"] == 50
    assert (row.get("covers") or row["quantity"]) == 50
    assert "{{" not in ans["text"] and "?" not in ans["text"]
    assert done(ev)["path"] == "fast_choice"
    slots = agent.store.get(did)["slots"]
    assert slots["proposal"] == ["2002", "1002"]  # the stored order stays for a later «второй»


@pytest.mark.parametrize("msg", ["давайте аналог", "российский берём"])
async def test_named_analog_resolves_to_the_analog_card(tmp_path, msg):
    agent, llm, kp = make_agent(tmp_path)
    did = seed(agent, SCENE, PICKS, last_cards=["3001"])
    ans = answer(await collect(agent, did, msg))
    assert llm.seen == []
    assert [r["offer_id"] for r in kp.calls[0]["items"]] == ["3001"]
    assert ans["kp_url"]


async def test_product_name_resolves(tmp_path):
    agent, llm, kp = make_agent(tmp_path)
    did = seed(agent, SCENE, PICKS, last_cards=["3001"])
    ans = answer(await collect(agent, did, "давайте Dr.Web Security Space"))
    assert llm.seen == []
    assert [r["offer_id"] for r in kp.calls[0]["items"]] == ["2002"]
    assert ans["kp_url"]


async def test_ordinal_with_no_proposal_asks_one_question(tmp_path):
    agent, llm, kp = make_agent(tmp_path)
    did = seed(agent, {"chosen_offers": ["1002"]}, ("1002",), last_cards=["1002"])
    ans = answer(await collect(agent, did, "давайте второй вариант"))
    assert llm.seen == [] and kp.calls == []
    assert ans["text"].count("?") == 1 and not ans["kp_url"] and not ans["cards"]


async def test_ordinal_out_of_range_asks(tmp_path):
    agent, llm, kp = make_agent(tmp_path)
    did = seed(agent, SCENE, PICKS, last_cards=["3001"])
    ans = answer(await collect(agent, did, "давайте третий вариант"))
    assert kp.calls == [] and ans["text"].count("?") == 1


# ---------------------------------------------------------------- consent with one candidate

async def test_consent_with_one_card_builds_kp(tmp_path):
    agent, llm, kp = make_agent(tmp_path)
    did = seed(agent, {"chosen_offers": ["1002"]}, ("1002",), last_cards=["1002"])
    ans = answer(await collect(agent, did, "да, подходит, оформляйте"))
    assert llm.seen == []
    assert ans["kp_url"] and kp.calls[0]["items"][0]["quantity"] == 50
    assert "итого" in ans["text"].lower() and "132 500" in ans["text"]  # 2650 x 50, rendered by the server


async def test_consent_after_ordinal_choice_uses_the_selected_variant(tmp_path):
    agent, llm, kp = make_agent(tmp_path)
    did = seed(agent, SCENE, PICKS, last_cards=["3001"])
    await collect(agent, did, "второй")
    ans = answer(await collect(agent, did, "Да, оформите КП."))
    assert [r["offer_id"] for r in kp.calls[-1]["items"]] == ["1002"]
    assert ans["kp_url"] and llm.seen == []


async def test_consent_with_two_candidates_builds_the_first_and_says_how_to_switch(tmp_path):
    # wave 8 (item 5): a consent after variants ALWAYS ends in a КП: the first variant, and how to take the other
    agent, llm, kp = make_agent(tmp_path)
    did = seed(agent, {"chosen_offers": ["2002", "1002"]}, ("2002", "1002"), last_cards=["2002", "1002"])
    ans = answer(await collect(agent, did, "давайте КП"))
    assert [r["offer_id"] for r in kp.calls[0]["items"]] == ["2002"] and ans["kp_url"] and llm.seen == []
    assert "второй" in ans["text"]
    # then the ordinal resolves against those two
    ans2 = answer(await collect(agent, did, "второй"))
    assert [r["offer_id"] for r in kp.calls[-1]["items"]] == ["1002"] and ans2["kp_url"], (ans2["text"], agent.store.get(did)["slots"])


async def test_consent_with_unknown_quantity_asks_then_builds(tmp_path):
    agent, llm, kp = make_agent(tmp_path)
    did = seed(agent, {"chosen_offers": ["1002"]}, (), last_cards=["1002"], qty=None)
    ans = answer(await collect(agent, did, "да, оформляйте"))
    assert kp.calls == [] and ans["text"].count("?") == 1 and llm.seen == []
    ans2 = answer(await collect(agent, did, "60"))
    assert ans2["kp_url"] and kp.calls[0]["items"][0]["quantity"] == 60 and llm.seen == []


async def test_consent_on_unpriced_card_hands_off(tmp_path):
    agent, llm, kp = make_agent(tmp_path)
    did = seed(agent, {"chosen_offers": ["4001"]}, (), last_cards=["4001"], qty=50)
    ans = answer(await collect(agent, did, "да, оформляйте"))
    assert kp.calls == [] and ans["handoff"] is True and ans.get("handoff_code") == "no_price"


async def test_consent_with_special_terms_goes_to_the_model(tmp_path):
    agent, llm, kp = make_agent(tmp_path, [{"text": "Передаю менеджеру.", "cards": [], "quick_replies": [],
                                             "sources": [], "handoff": True}])
    did = seed(agent, SCENE, PICKS, last_cards=["3001"])
    await collect(agent, did, "берём первый, но нужна отсрочка платежа на 60 дней и закупка по 44-ФЗ")
    assert llm.seen  # the code path does not take special terms


async def test_plain_yes_to_a_question_is_not_a_choice(tmp_path):
    agent, llm, kp = make_agent(tmp_path, [{"text": "Хорошо, сколько пользователей нужно?", "cards": [],
                                             "quick_replies": [], "sources": [], "handoff": False}])
    did = seed(agent, {}, (), last_cards=[])
    await collect(agent, did, "да")
    assert llm.seen and kp.calls == []


# ---------------------------------------------------------------- the proposal order survives an analog answer

async def test_analog_answer_keeps_the_proposal_order(tmp_path):
    def analog_answer(msgs):
        return {"text": "Предложенный продукт сам российский, ниже ещё один российский вариант.",
                "cards": ["2002"], "quick_replies": [], "sources": ["ru:drweb-dss"], "handoff": False}
    script = [
        [tool("price_offer", offer_id="2001", quantity=50), tool("price_offer", offer_id="1002", quantity=50)],
        {"text": "Два варианта для 50 сотрудников. Какой ближе?", "cards": ["2001", "1002"], "quick_replies": [],
         "sources": [], "handoff": False},
        [tool("find_analogs", line_id="drweb-dss", russian_only=True)],
        analog_answer,
    ]
    agent, llm, kp = make_agent(tmp_path, script)
    agent.store.create("d2")
    agent.store.update_slots("d2", {"quantity": 50, "proposed": True})
    await collect(agent, "d2", "покажите варианты")
    assert agent.store.get("d2")["slots"]["proposal"] == ["2001", "1002"]
    a2 = answer(await collect(agent, "d2", "а есть ли российский аналог?"))
    assert [c["offer_id"] for c in a2["cards"]] == ["2002"]
    slots = agent.store.get("d2")["slots"]
    assert slots["proposal"] == ["2001", "1002"] and slots["side_offers"] == ["2002"]
    n_calls = len(llm.seen)
    a3 = answer(await collect(agent, "d2", "подходит, давайте первый вариант"))
    assert len(llm.seen) == n_calls
    assert [r["offer_id"] for r in kp.calls[0]["items"]] == ["2001"] and a3["kp_url"]


# ---------------------------------------------------------------- an answer text must be a sentence

def _seen():
    s = Seen()
    s.add_offer("1002", name=OFFERS["1002"]["display_name"], article=OFFERS["1002"]["article"])
    return s


PICK_1002 = {"1002": _pick("1002", 50)}


@pytest.mark.parametrize("text", ["{{total:1002}}", "135 765 ₽", "Итого: {{total:1002}}", "{{price:1002}} ₽.",
                                  "Цена {{price:1002}}", "…", "50"])
def test_bare_amount_is_rejected(text):
    res = check_answer({"text": text, "cards": ["1002"], "quick_replies": [], "sources": [], "handoff": False},
                       _seen(), client_text="сколько стоит", picks=PICK_1002)
    assert not res.ok and NOT_SENTENCE_ERR in res.errors


@pytest.mark.parametrize("text", ["Подходит?", "Здравствуйте! Чем помочь?", "Итого за 50 узлов выходит {{total:1002}}.",
                                  "Готово, черновик ниже."])
def test_real_sentences_pass(text):
    res = check_answer({"text": text, "cards": ["1002"], "quick_replies": [], "sources": [], "handoff": False},
                       _seen(), client_text="сколько стоит", picks=PICK_1002)
    assert NOT_SENTENCE_ERR not in res.errors


def test_repair_builds_a_sentence_from_the_card():
    bad = {"text": "{{total:1002}}", "cards": ["1002"], "quick_replies": [], "sources": [], "handoff": False}
    fixed = repair(bad, [NOT_SENTENCE_ERR], PICK_1002, {})
    assert fixed is not None
    assert "{{name:1002}}" in fixed["text"] and "{{total:1002}}" in fixed["text"]
    again = check_answer(fixed, _seen(), client_text="сколько стоит", picks=PICK_1002)
    assert again.ok, again.errors


def test_repair_with_no_card_gives_up():
    assert repair({"text": "135 765 ₽", "cards": [], "quick_replies": [], "sources": [], "handoff": False},
                  [NOT_SENTENCE_ERR], {}, {}) is None


async def test_loop_turns_a_bare_total_into_a_sentence(tmp_path):
    script = [[tool("price_offer", offer_id="1002", quantity=50)],
              {"text": "{{total:1002}}", "cards": ["1002"], "quick_replies": [], "sources": [], "handoff": False}]
    agent, llm, kp = make_agent(tmp_path, script)
    agent.store.create("d3")
    agent.store.update_slots("d3", {"quantity": 50, "proposed": True})
    ans = answer(await collect(agent, "d3", "сколько будет стоить KES на 50 узлов"))
    assert len(llm.seen) == 2  # no second model round for the repair
    assert "132 500" in ans["text"] and "Kaspersky" in ans["text"]
    assert choice.is_sentence(ans["text"])
    assert json.dumps(ans, ensure_ascii=False).count("{{") == 0


# ---------------------------------------------------------------- wave 10, batch 2 (E): consent and requisites together

async def test_consent_with_requisites_in_one_message_builds_the_kp(tmp_path):
    agent, llm, kp = make_agent(tmp_path)
    did = seed(agent, {"chosen_offers": ["1002"]}, ("1002",), last_cards=["1002"])
    ans = answer(await collect(agent, did, "да, оформите КП. Компания ООО «Ромашка», ИНН 7707083893, КПП 770701001"))
    assert llm.seen == []
    assert ans["kp_url"] and kp.calls and kp.calls[-1]["items"][0]["offer_id"] == "1002"
    assert "7707083893" not in ans["text"]
