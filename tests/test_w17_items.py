"""Wave 17: the customer's own scenario made stable by code, and the task owner's juror items of round R06.
Real feed data (var/catalog.sqlite) where marked. Client phrases are paraphrases."""
from __future__ import annotations

from pathlib import Path

import pytest

from app.agent import tools as T
from app.agent.checker import Seen
from app.agent.memory import DialogStore
from tests.fakes import FakeKB, FakeKP, ScriptedLLM

DB = Path(__file__).resolve().parent.parent / "var" / "catalog.sqlite"
real = pytest.mark.skipif(not DB.exists(), reason="needs var/catalog.sqlite")

KTSB = {"offer_id": "5066", "name": "Kaspersky Total Security для бизнеса базовая лицензия на 1 год по количеству узлов",
        "unit_kind": "node", "price_unit": "per_unit"}


@pytest.fixture(scope="module")
def cat():
    from app.catalog.store import Catalog

    return Catalog(str(DB))


def _ctx(tmp_path, texts, catalog=None):
    st = DialogStore(tmp_path / "s.sqlite")
    did = st.create()
    for t in texts[:-1]:
        st.add_message(did, "user", t)
    return T.ToolContext(catalog=catalog, kb=FakeKB(), kp_builder=None, store=st, dialog_id=did, seen=Seen(),
                         picks={}, client_text=texts[-1])


def _agent(tmp_path, catalog):
    from app.agent.loop import Agent

    return Agent(llm=ScriptedLLM([]), catalog=catalog, kb=FakeKB(), kp_builder=FakeKP(tmp_path / "kp"),
                 store=DialogStore(tmp_path / "d.sqlite"), log_dir=tmp_path / "logs")


# ---------------------------------------------------------------- item 0: «50 сотрудников» is 50, never 51 / 52
FIRST = "хотим защитить почту и файлы, у нас 50 сотрудников"


@pytest.mark.parametrize("second", [
    "Нужно на 50. Есть 50 рабочих станций Windows, 1 почтовый сервер, 1 файловый сервер.",
    "50 рабочих станций, один почтовый сервер",
])
def test_staff_total_wins_over_the_server_sum(tmp_path, second):
    ctx = _ctx(tmp_path, [FIRST, second])
    assert T.seat_quantity(T.client_answers(ctx)) == 50
    assert T.unit_quantity(ctx, KTSB, 51) == (50, False)


def test_server_sum_stays_with_no_stated_total(tmp_path):
    ctx = _ctx(tmp_path, ["антивирус на 22 ПК + 2 сервера"])
    assert T.seat_quantity(T.client_answers(ctx)) is None
    assert T.unit_quantity(ctx, KTSB, 22) == (24, False)
    ctx = _ctx(tmp_path, ["нужно на 22 ПК + 2 сервера"])
    assert T.unit_quantity(ctx, KTSB, 22) == (24, False)


@real
def test_need_variants_takes_the_staff_count_not_the_model_sum(cat, tmp_path):
    ctx = _ctx(tmp_path, [FIRST, "Exchange, 50 рабочих станций Windows, 1 почтовый сервер, 1 файловый сервер"], cat)
    ctx.dialog_slots["questions_asked"] = 1
    data, _ = T._need_variants({"category_ids": [650], "quantity": 52, "query": "Exchange"}, ctx)
    qs = [v.get("quantity") for v in data["variants"] if v.get("offer")]
    assert 52 not in qs and 51 not in qs
    assert ctx.slot_updates.get("quantity") == 50


@real
def test_first_proposal_cards_are_the_code_pair(cat, tmp_path):
    """The model dropped or swapped a variant: the cards are the two the code ranked, in that order."""
    agent = _agent(tmp_path, cat)
    st = agent.store
    did = st.create()
    st.add_message(did, "user", FIRST)
    st.update_slots(did, {"need": "почта и файлы", "questions_asked": 1})
    ctx = T.ToolContext(catalog=cat, kb=FakeKB(), kp_builder=None, store=st, dialog_id=did, seen=Seen(), picks={},
                        client_text="Exchange, рабочие места на Windows, новая лицензия на год",
                        dialog_slots=st.get(did)["slots"])
    ctx.variant_ids = ["229556", "5066", "4986"]
    ctx.variant_pair = ["229556", "5066"]
    for cards in (["229556", "4986"], ["5066", "229556"], ["229556"]):
        ans = {"text": "Вот варианты.", "cards": cards, "quick_replies": [], "sources": [], "handoff": False}
        errors, fix, now = agent._guards(ans, ctx, st.get(did), ctx.client_text)
        assert fix.get("cards") == ["229556", "5066"], cards
        assert now and "{{name:229556}}" in fix["text"] and "{{name:5066}}" in fix["text"]
    ok = {"text": "Вот варианты.", "cards": ["229556", "5066"], "quick_replies": [], "sources": [], "handoff": False}
    errors, fix, _ = agent._guards(ok, ctx, st.get(did), ctx.client_text)
    assert "cards" not in fix


# ---------------------------------------------------------------- item 1: a property from the offer's name and params
@real
@pytest.mark.parametrize("q,offer,want", [
    ("в Office 2024 для дома и бизнеса есть русский язык?", "473582", "русская версия"),
    ("есть ли русский язык в Office 2024 для дома и бизнеса?", "473582", "русская версия"),
    ("Windows 11 Pro поставляется электронно?", "380385", "электронная"),
    # wave 18 (j17-100903): a greeting and intent words around the product name
    ("добрый день! хотим приобрести лицензию office 2024 для дома и бизнеса. подскажите, в вашей версии есть "
     "русский язык?", "473582", "русская версия"),
])
def test_property_answer_from_card(cat, q, offer, want):
    from app.agent import props

    r = props.answer(cat, q)
    assert r and r["offer_id"] == offer and want in r["text"] and r["text"].startswith("Да")


@real
def test_platform_absent_is_not_a_bare_no(cat):
    from app.agent import props

    r = props.answer(cat, "Microsoft Office для дома и бизнеса 2024 под мак пойдёт?")
    assert r and not r["text"].startswith("Нет") and "macOS там не указан" in r["text"]


@real
@pytest.mark.parametrize("q", ["не знаю, что нужно, но хотим защитить почту и файлы на 50 сотрудников",
                               "нужен MDaemon Standard", "фотошоп по подписке почем?", "дайте скидку 15 %",
                               "Exchange, рабочие места на Windows, новая лицензия на год"])
def test_property_path_leaves_other_turns(cat, q):
    from app.agent import props

    assert props.answer(cat, q) is None


# ---------------------------------------------------------------- item 4: a year is never a budget
@pytest.mark.parametrize("text,budget", [("считаем бюджет на 2027", None), ("бюджет 2026 года", None),
                                         ("бюджет до 300 000 рублей", 300000), ("в пределах 150 тыс.", 150000),
                                         ("бюджет 250000", 250000)])
def test_budget_needs_money(text, budget):
    from app.agent.codeflow import client_budget

    assert client_budget(text) == budget


# ---------------------------------------------------------------- item 5: English line words are line-name aliases
@real
def test_business_standard_is_the_russian_line(cat):
    ctx = T.ToolContext(catalog=cat, kb=FakeKB(), kp_builder=None, store=None, dialog_id="d", seen=Seen(), picks={},
                        client_text="Kaspersky Business Standard для образования")
    data, _ = T._catalog_search({"query": "Kaspersky Business Standard для образования"}, ctx)
    assert ctx.edition_absent is None
    assert data["lines"][0]["title"] == "Kaspersky Endpoint Security для бизнеса Стандартный"
    ctx2 = T.ToolContext(catalog=cat, kb=FakeKB(), kp_builder=None, store=None, dialog_id="d", seen=Seen(), picks={},
                         client_text="нужен MDaemon Standard")
    T._catalog_search({"query": "MDaemon Standard"}, ctx2)
    assert ctx2.edition_absent and ctx2.edition_absent["word"] == "Standard"  # the customer's own example stays


# ---------------------------------------------------------------- items 6, 7: hand-off and template texts
def test_special_terms_text_names_the_ask():
    from app.agent import policy
    from app.agent.loop import special_what

    assert policy.discount_ask("5% мало, нам нужно минимум 15%")["percent"] == 15
    assert special_what("5% мало, нам нужно минимум 15%") == "скидка 15 %"
    assert special_what("а с отсрочкой платежа 30 дней можно?") == "отсрочка платежа"


def test_absence_sentence_never_quotes_a_client_clause():
    from app.agent.loop import absent_name, absent_text, how_to_body

    assert absent_name("проверка требует Kaspersky Security Center") == "Kaspersky Security Center"
    assert absent_text("этого продукта") == "Такой позиции в каталоге магазина нет."
    assert how_to_body("Да, оплатить можно картой.") == "Оплатить можно картой."
