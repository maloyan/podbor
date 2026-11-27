"""Knowledge-base themes added 2026-11-27 from the unanswered rows of the replay of the 495 real requests.

Each new entry is found by 2 paraphrased questions (own words, not the client texts), and the entries of the
same area that existed before still win their own questions.
"""
import pytest

from app.kb.kb import KnowledgeBase

NEW = {
    "subscription_seats_change": ["в подписке надо сократить лицензии с двадцати до пятнадцати, как это сделать",
                                  "как докупить ещё лицензий в нашу подписку google workspace"],
    "subscription_add_user": ["хочу дать доступ к панели управления подписками ещё одному сотруднику",
                              "как пригласить коллегу администратором в аккаунт подписки"],
    "subscription_change_owner": ["как передать роль владельца аккаунта подписки другому человеку",
                                  "сменить владельца в панели управления подписками"],
    "subscription_invoice_email": ["как сделать, чтобы счета по подписке приходили на почту бухгалтерии",
                                   "задать дополнительный адрес для счетов по подписке"],
    "subscription_price_changed": ["почему счёт по подписке в этом месяце больше прежнего",
                                   "в кабинете подписки неправильная сумма к оплате"],
    "lk_change_email": ["как сменить адрес электронной почты в личном кабинете софтлайн",
                        "поменялась почта, как обновить её в аккаунте"],
    "company_orders_access": ["как видеть заказы всех сотрудников нашей организации в кабинете",
                              "хотим общий доступ к заказам компании в личном кабинете"],
    "m365_home_extend": ["если куплю microsoft 365 персональный сейчас, текущий срок сгорит",
                         "продлится ли подписка microsoft 365 от даты окончания старой"],
    "m365_switch_plan": ["можно поменять microsoft 365 персональный на семейный",
                         "переход с персонального microsoft 365 на для семьи, что с остатком срока"],
    "cryptopro_version_update": ["у нас криптопро 4.0 на сервере, можно обновить до пятой версии",
                                 "нужна ли новая лицензия криптопро при переходе на новую версию"],
    "academic_license": ["какие документы нужны учебному заведению для академической лицензии",
                         "кто может покупать академические версии программ"],
    "windows_licensing_terms": ["доступны ли расширенные обновления esu для windows 10",
                                "можно ли апгрейд лицензии windows server 2012 r2 до 2022"],
    "invoice_timing": ["как долго ждать счёт на оплату", "когда будет готов счёт после оформления заказа"],
    "invoice_where_sent": ["на какую почту придёт счёт", "куда пришлют счёт на оплату"],
    "invoice_signature": ["счёт будет с подписью и печатью", "кто подписывает счёт"],
    "stock_availability": ["это оборудование есть в наличии",
                           "товар в наличии или под заказ"],
}


@pytest.fixture(scope="module")
def kb(tmp_path_factory):
    return KnowledgeBase(db_path=tmp_path_factory.mktemp("kb") / "d.sqlite")


@pytest.mark.parametrize("want,query", [(k, q) for k, qs in NEW.items() for q in qs])
def test_new_entry_found_first(kb, want, query):
    hits = kb.search(query, k=3)
    assert hits and hits[0].id == want, (query, [(h.id, round(h.score, 3)) for h in hits])


@pytest.mark.parametrize("query,want", [
    ("как продлить лицензию, срок заканчивается", "renewal"),
    ("можно получить пробную версию программы", "trial"),
    ("как отменить заказ", "cancel_change_order"),
    ("как оплатить продление в softline подписки", "subscription_payment"),
    ("как долго ждать ответ на мой запрос", "request_waiting"),
    ("доставите коробку курьером в другой регион", "physical_delivery"),
])
def test_old_entries_keep_their_questions(kb, query, want):
    hits = kb.search(query, k=3)
    assert hits and hits[0].id == want, (query, [(h.id, round(h.score, 3)) for h in hits])


@pytest.mark.parametrize("query,want", [
    ("можно получить тестовый образ продукта для ознакомления", "trial"),
    ("оставил запрос цены с номером, будет ли ответ", "request_waiting"),
])
def test_new_forms_of_old_entries(kb, query, want):
    hits = kb.search(query, k=3)
    assert hits and hits[0].id == want, (query, [(h.id, round(h.score, 3)) for h in hits])


def test_handoff_entries_say_manager(kb):
    for eid in ("subscription_price_changed", "academic_license", "windows_licensing_terms", "invoice_signature"):
        e = kb._by_id[eid]
        assert e["handoff"] is True and "уточнит менеджер" in e["answer"]


def test_no_price_in_new_answers(kb):
    import re
    for eid in NEW:
        assert not re.search(r"\d\s*(₽|руб)", kb._by_id[eid]["answer"]), eid


def test_vat_answer_says_final_prices_and_spells_the_law_out(kb):
    a = kb._by_id["price_vat"]["answer"]
    assert "конечные" in a and "подпункту 26 пункта 2 статьи 149 НК РФ" in a and "пп." not in a
    hits = kb.search("цены указаны с ндс?", k=2)
    assert hits[0].id == "price_vat"
