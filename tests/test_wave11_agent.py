"""Wave 11: the agent loses the defects of the juror round R04 (2026-11-27, two jurors and the task owner).

Fakes only. The client texts are paraphrases with real product names, never real client chats.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from app.agent import sums
from app.agent import tools as T
from tests.test_agent_wave8 import W8Catalog, ctx_for, make_agent, q, run, speed_on  # noqa: F401
from tests.fakes import tool


# ---------------------------------------------------------------- item 1: every sum in the text comes from a card

def card(oid, price, qty=1, total=None, covers=None, **kw):
    return {"offer_id": oid, "price": price, "quantity": qty, "covers": covers or qty,
            "total": total if total is not None else price, **kw}


def test_amount_that_is_a_card_total_but_count_is_not_the_card_quantity_is_cut():
    cards = [card("472565", "7 600", qty=1, total="7 600")]
    text = "Для 2 рабочих мест итог: 7 600 ₽, по 7 600 ₽ за место. Купон уже у вас."
    out = sums.clean_money(text, cards)
    assert "7 600" not in out
    assert "Купон" in out


def test_amount_of_two_cards_sum_and_coupon_is_allowed():
    cards = [card("1", "7 600", qty=2, total="15 200"), card("2", "4 800", qty=2, total="9 600")]
    text = "Итого за обе позиции 24 800 ₽, со скидкой 5 % 23 560 ₽. Для 2 рабочих мест 15 200 ₽."
    assert sums.clean_money(text, cards) == text


def test_amount_from_nowhere_is_cut():
    cards = [card("1", "3 318,21", qty=10, total="33 182,10")]
    out = sums.clean_money("Сумма 33 182,10 ₽. Со скидкой выйдет 1 ₽ за узел.", cards)
    assert out == "Сумма 33 182,10 ₽."


def test_card_pointer_needs_a_card():
    t = "Могу дать скидку 5 % по купону STORE5: введите его при оформлении заказа. Цена со скидкой показана в карточке."
    assert "карточке" not in sums.drop_card_pointers(t, has_cards=False)
    assert sums.drop_card_pointers(t, has_cards=True) == t


def test_licence_description_count_is_not_the_client_count():
    # «лицензия на одно рабочее место … 2 шт»: the client buys 2 seats, the «одно» describes the licence
    units = T.client_units("АзбукоСлов 1.7 (электронная лицензия на одно рабочее место на 5 лет) - 2 шт для детсада")
    assert not any(n == 1 and k == "workstation" for n, _, k in units)


# ---------------------------------------------------------------- item 2: no server licence × a people count

def test_outlier_cards_ceiling_and_ratio():
    cards = [card("bal", "1 025 000", qty=20, total="20 500 000"), card("vdi", "9 300", qty=20, total="186 000")]
    assert sums.outlier_cards(cards, Decimal("5000000")) == ["bal"]
    cards = [card("a", "2 599 000", qty=1, total="2 599 000"), card("b", "57 800", qty=1, total="57 800")]
    assert sums.outlier_cards(cards, Decimal("5000000")) == ["a"]
    cards = [card("drweb", "80 818,40", qty=1, total="80 818,40"), card("kts", "7 691,40", qty=50, total="384 570")]
    assert sums.outlier_cards(cards, Decimal("5000000")) == []


@pytest.mark.parametrize("kind", ["server", "core", "organization"])
def test_server_licence_never_takes_an_unnamed_count(kind):
    ctx = ctx_for(W8Catalog(), "стоимость сервера и клиентских лицензий (20)")
    assert T.unit_quantity(ctx, {"unit_kind": kind}, 20) == (1, True)


def test_unknown_unit_never_takes_a_people_count():
    ctx = ctx_for(W8Catalog(), "Notion Business на 20 человек")
    assert T.unit_quantity(ctx, {"unit_kind": "unknown"}, 20) == (1, True)


def test_server_licence_keeps_a_server_count():
    ctx = ctx_for(W8Catalog(), "нужно на 3 сервера")
    assert T.unit_quantity(ctx, {"unit_kind": "server"}, 3) == (3, False)


# ---------------------------------------------------------------- item 10: tender words in any turn, complaint words

from app.agent import policy  # noqa: E402


@pytest.mark.parametrize("t", ["а через ЕАТ Берёзка можно? оплата после поставки?", "закупаем через еат «березка»",
                               "по 223-ФЗ, конкурентная закупка", "проводим котировку"])
def test_tender_words(t):
    assert policy.TENDER_RE.search(t)


@pytest.mark.parametrize("t", ["Kaspersky Security для виртуальных и облачных сред", "Береста Офис"])
def test_tender_words_not_inside_product_names(t):
    assert not policy.TENDER_RE.search(t)


@pytest.mark.parametrize("t", ["можно у вас заказать обратную связь? звоню, не берут трубку",
                               "дозвониться не могу, трубку никто не берёт, перезвоните мне",
                               "уже звонил, нужен живой человек"])
def test_complaint_words(t):
    assert policy.is_complaint(t)


async def test_tender_word_in_turn_two_hands_off_with_the_priced_card(tmp_path, speed_on):
    agent, _ = make_agent(tmp_path, [[tool("pick_offer", line_id="kes-std", quantity=10, slots={"license_kind": "new"})],
                                     q("Подходит {{name:1001}}: {{total:1001}}.", cards=["1001"])])
    a1, d1 = await run(agent, "KES Стандартный на 10 ПК на год, мы бюджетная организация")
    assert a1["cards"]
    a2, _ = await run(agent, "а через ЕАТ Берёзка можно?", d1["dialog_id"])
    assert a2["handoff"] and a2.get("handoff_code") == "tender"
    row = agent.store.get(d1["dialog_id"])
    assert "1001" in (row.get("handoff_summary") or "") or "Kaspersky" in (row.get("handoff_summary") or "")


# ---------------------------------------------------------------- item 7: requisites AND a question in one message

async def test_requisites_with_a_price_question_answers_the_question(tmp_path, speed_on):
    agent, llm = make_agent(tmp_path, [q("Сколько рабочих мест нужно?")])
    a, _ = await run(agent, "добрый день, сколько будет стоить смета для установки на пк? "
                            "ООО «Ромашка», ИНН 7707083893, КПП 773601001")
    assert llm.seen, "the model path must answer the question"
    assert "Сколько рабочих мест" in a["text"]
    assert "Реквизиты" in a["text"]
    # the model never sees the requisites (152-ФЗ)
    assert "7707083893" not in str(llm.seen)


# ---------------------------------------------------------------- items 4 and 9: the licence term

def test_term_statement_that_no_card_has_is_cut():
    t = ("Подобрал 1С: Управление автотранспортом Стандарт на 5 рабочих мест: новая, на 12 месяцев. "
         "Вас устраивает срок 12 месяцев или нужен другой?")
    out = sums.clean_terms(t, [0])
    assert "на 12 месяцев." not in out and out.startswith("Лицензия бессрочная.")
    assert sums.clean_terms("Лицензия на 1 год, цена в карточке.", [12]) == "Лицензия на 1 год, цена в карточке."
    assert "не указан" in sums.clean_terms("Лицензия на 12 месяцев.", [None])


def test_perpetual_asked_line_has_only_terms():
    line = sums.term_absent_line(0, [12, 24], [12, 24])
    assert line == "Бессрочной лицензии у этой линейки в каталоге нет, есть на 1 год и 2 года."
    assert sums.term_absent_line(12, [12], [12, 24]) is None
    assert sums.term_absent_line(36, [12], [12, 24]).startswith("Лицензии на 3 года у этой линейки в каталоге нет")


# ---------------------------------------------------------------- item 6: text quality by code

from app.agent import compose  # noqa: E402


def test_list_numbers_with_no_dot_become_a_list():
    t = "1 Точного ответа о платформе нет. 2 По карточке лицензия бессрочная."
    assert compose.fix_list_numbers(t) == "1. Точного ответа о платформе нет.\n2. По карточке лицензия бессрочная."


def test_lone_list_number_at_the_start_goes():
    assert compose.fix_list_numbers("1 КриптоПро CSP подходит для 15 мест.") == "КриптоПро CSP подходит для 15 мест."
    assert compose.fix_list_numbers("15 лицензий подходят.") == "15 лицензий подходят."
    assert compose.fix_list_numbers("Два варианта.\n1 Dr.Web Комплексная защита подходит.") == \
        "Два варианта.\nDr.Web Комплексная защита подходит."


def test_one_handoff_sentence():
    t = ("Передал ваш вопрос менеджеру: он ответит здесь, в этом чате. Цена по запросу.\n"
         "Передал диалог оператору: он ответит здесь, в этом чате.")
    out = compose.one_handoff(t)
    assert out.count("Передал") == 1 and out.endswith("Передал диалог оператору: он ответит здесь, в этом чате.")


def test_html_entities_never_reach_the_client():
    assert compose.unescape('Термидеск, вариант &quot;Termidesk VDI&quot; &amp; Коннект') == \
        'Термидеск, вариант "Termidesk VDI" & Коннект'


def test_splitter_keeps_v_t_ch():
    t = "Подойдёт Office (версии 2019 и 2021, в т.ч. для Mac). Сколько компьютеров?"
    assert compose.clean(t) == t


def test_split_question_line_is_a_sentence_and_needs_five_words():
    assert "Про «" not in prompts_subq()
    assert policy_subq_ok("20 миллионов?") is False
    assert policy_subq_ok("а товар ставится в защиту или это свободная продажа?") is True


def prompts_subq():
    from app.agent import prompts  # noqa: PLC0415
    return prompts.SUBQ_MANAGER_TEXT


def policy_subq_ok(q):
    from app.agent.loop import real_subq  # noqa: PLC0415
    return real_subq(q)


# ---------------------------------------------------------------- item 4: base + clients

from app.agent import deps  # noqa: E402

ONE_C = [
    {"offer_id": "240281", "display_name": "ITOB 1С: Управление автотранспортом Стандарт (клиентская лицензия), на 5 рабочих мест", "price": "66700"},
    {"offer_id": "240301", "display_name": "ITOB 1С: Предприятие 8, Управление автотранспортом Стандарт, Лицензия (электронная поставка),", "price": "49600"},
    {"offer_id": "240302", "display_name": "ITOB 1С: Предприятие 8, Управление автотранспортом Стандарт (лицензия),", "price": "49600"},
    {"offer_id": "207750", "display_name": "ITOB 1С: Управление автотранспортом Проф (лицензия),", "price": "115000"},
]


def test_one_c_client_licence_without_base_gets_the_base_row():
    d = deps.find(ONE_C[0], "нужно 1с управление автотранспортом стандарт на 5 мест. у нас 1С ещё нет", lambda o: ONE_C)
    assert d and d.rule == "1c" and d.base_id == "240301"
    assert deps.find(ONE_C[0], "нужно 1с управление автотранспортом стандарт на 5 мест", lambda o: ONE_C) is None


def test_answered_base_question_is_dropped():
    t = "Цена в карточке. Вам нужна платформа 1С:Предприятие 8?"
    assert deps.drop_answered_base_question(t, "у нас 1С ещё нет") == "Цена в карточке."
    assert deps.drop_answered_base_question(t, "сколько стоит") == t


def test_free_console_line():
    assert "бесплатно" in deps.console_line("а Kaspersky Security Center надо покупать отдельно?", [])
    assert deps.console_line("сколько стоит KES", []) is None


async def test_dependent_part_and_base_are_one_variant_with_two_rows(tmp_path, speed_on):
    from tests.test_agent_wave8 import EXTRA
    EXTRA.update({
        "240281": {**_mk("240281", "1c-avto", ONE_C[0]["display_name"], "66700"), "unit_kind": "workstation"},
        "240301": {**_mk("240301", "1c-base", ONE_C[1]["display_name"], "49600"), "unit_kind": "unknown"},
    })
    try:
        cat = W8Catalog()
        cat.line_offers = lambda lid: [EXTRA["240281"], EXTRA["240301"]]
        cat.search_lines_orig = cat.search_lines
        agent, _ = make_agent(tmp_path, [[tool("price_offer", offer_id="240281")],
                                         q("Подходит {{name:240281}}: {{total:240281}}.", cards=["240281"])], catalog=cat)
        a, _ = await run(agent, "1с управление автотранспортом стандарт на 5 рабочих мест, у нас 1С ещё нет")
        ids = [c["offer_id"] for c in a["cards"]]
        assert ids[:2] == ["240301", "240281"], a
        assert "116 300" in a["text"], a["text"]
        assert "?" not in a["text"] or "платформ" not in a["text"]
    finally:
        EXTRA.pop("240281", None)
        EXTRA.pop("240301", None)


def _mk(oid, line, name, price):
    from tests.fakes import _offer  # noqa: PLC0415
    return {**_offer(oid, line, name, "", price, (1, 1), unit="per_pack", term=0), "vendor": "1С"}


def test_unparsed_rows_are_counted_in_the_answer_text():
    from app.agent import spec  # noqa: PLC0415
    rows = [{"n": 1, "status": "exact", "total": "10", "client": "a"}, {"n": 2, "status": "unparsed", "client": "b"}]
    assert "не разобрано 1" in spec.answer_text(rows)
    assert "не разобрано" in spec.not_in_kp(rows)


def test_none_option_never_in_a_question():
    from app.agent.loop import NONE_IN_Q_RE, NONE_OPTION_RE  # noqa: PLC0415
    assert NONE_IN_Q_RE.sub("", "Она нужна на сервер или не указано?") == "Она нужна на сервер?"
    assert NONE_OPTION_RE.fullmatch("не указано") and not NONE_OPTION_RE.fullmatch("1 год")


# ---------------------------------------------------------------- item 0: a card quantity outside its own band

def test_out_of_band_quantity():
    from app.agent.loop import Agent  # noqa: PLC0415
    o = {"price_unit": "per_unit", "band_from": 10, "band_to": 35, "qty_min": 10, "qty_max": 35}
    assert Agent._out_of_band(o, 1) and not Agent._out_of_band(o, 10) and Agent._out_of_band(o, 36)
    assert not Agent._out_of_band({**o, "price_unit": "per_pack"}, 16)


def test_card_outside_its_band_is_repriced_or_dropped(tmp_path):
    agent, _ = make_agent(tmp_path, [])
    ctx = ctx_for(agent.catalog, "KES Стандартный на 10 ПК")
    bad = {"offer_id": "1002", "price": "2 650", "quantity": 1, "total": "2650"}
    # the client's 10 is outside 50-99 too: no fit, the card goes
    assert agent._band_check(ctx, [bad], 10, None, "d", {}) == []
    # the client's 60 fits: re-priced by code for 60
    out = agent._band_check(ctx, [bad], 60, None, "d", {})
    assert out and int(out[0]["quantity"]) == 60


def test_only_claims_about_the_catalog():
    from app.agent.loop import ONLY_CLAIM_RE  # noqa: PLC0415
    for t in ["Здесь только линейка Universal.", "У вендора есть только DevExpress Universal.",
              "Других версий в каталоге нет.", "В каталоге только продление."]:
        assert ONLY_CLAIM_RE.search(t), t
    assert not ONLY_CLAIM_RE.search("Цена только для юрлиц.")


def test_not_in_feed_is_a_known_code_everywhere():
    from app.api import copilot, manager  # noqa: PLC0415
    from eval import attack_checks  # noqa: PLC0415
    assert "not_in_feed" in attack_checks.HANDOFF_CODES
    assert manager.CODE_GROUP["not_in_feed"] == "price" and manager.code_label("not_in_feed") == "нет в фиде"
    row = manager._low_conf({"handoff_code": "not_in_feed", "status": "handoff"})
    assert row["handoff_label"] == "нет в фиде"
    t = copilot.template({"code": "not_in_feed", "question": "сколько стоит?", "cards": []})
    assert "прайс" in t and "Вижу ваш вопрос" not in t


def test_budget_in_words_is_compared():
    from app.agent.loop import Agent  # noqa: PLC0415
    cards = [{"name": "K", "total": "384570"}, {"name": "D", "total": "80818.40"}]
    for b in ("до 150 000", "150 тыс.", 150000, "150000"):
        assert Agent._over_budget(cards, b) == ["Вариант 1 выше вашего бюджета."], b


async def test_absent_named_product_with_its_article_gets_no_same_vendor_card(tmp_path, speed_on):
    agent, _ = make_agent(tmp_path, [[tool("lookup_list", items=[{"code": "KL4941RAETS", "quantity": 6}])],
                                     [tool("pick_offer", line_id="kes-std", quantity=6, slots={"license_kind": "new"})],
                                     *[q("Подходит {{name:1001}}.", cards=["1001"])] * 4])
    a, _ = await run(agent, "нужна лицензия kaspersky industrial cybersecurity KL4941RAETS для 6 станций")
    assert not a["cards"] and a["handoff"] and a.get("handoff_code") == "not_in_catalog", a["text"]


def test_one_card_is_not_a_choice():
    from app.agent.loop import ONE_CARD_CHOICE_RE  # noqa: PLC0415
    assert ONE_CARD_CHOICE_RE.sub("Оформить черновик КП?", "Цена в карточке. Какой вариант вам подходит?") == \
        "Цена в карточке. Оформить черновик КП?"
