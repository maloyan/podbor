import pytest

from app.agent.checker import Seen, check_answer, parse_final


def seen():
    s = Seen()
    s.add_offer("1002", name="Kaspersky Endpoint Security для бизнеса Стандартный, 50-99 узлов, 1 год",
                article="KL4863RAQFS", band=(50, 99))
    s.add_offer("2001", name="Dr.Web Desktop Security Suite, Комплексная защита, 50 ПК, 1 год",
                article="LBW-BC-12M-50-A3")
    s.add_line("kes-std", "Kaspersky Endpoint Security для бизнеса Стандартный", vendor="Kaspersky")
    s.add_line("mdaemon", "MDaemon Messaging Server Enterprise 2024", vendor="MDaemon Technologies")
    s.add_source("kb:delivery", "Электронная доставка", "https://store.softline.ru/delivery_info/")
    s.add_number(50)
    s.add_words("Безопасность / Защита почты")
    return s


def ans(text, **kw):
    base = {"text": text, "cards": [], "quick_replies": [], "sources": [], "handoff": False}
    base.update(kw)
    return base


def test_parse_final_accepts_fenced_json():
    d, err = parse_final('Вот ответ:\n```json\n{"text": "Привет", "cards": []}\n```')
    assert err is None and d["text"] == "Привет"


def test_parse_final_turns_plain_text_into_text_only_answer():
    d, err = parse_final("Сколько у вас сотрудников?")
    assert err is None and d["text"] == "Сколько у вас сотрудников?" and d["cards"] == []
    assert not check_answer("Цена 3000 руб.", seen()).ok


def test_parse_final_rejects_empty():
    d, err = parse_final("  ")
    assert d is None and err


def test_valid_answer_passes():
    r = check_answer(ans("Подойдут два варианта: Kaspersky Endpoint Security и Dr.Web Desktop Security Suite для 50 сотрудников.",
                         cards=["1002", 2001], sources=["kb:delivery"]), seen())
    assert r.ok, r.errors
    assert r.answer["cards"] == ["1002", "2001"]


def test_schema_errors():
    r = check_answer({"text": "", "cards": "x", "handoff": "yes"}, seen())
    assert not r.ok
    assert any("text" in e for e in r.errors)
    assert any("cards" in e for e in r.errors)


def test_unknown_card_id_fails():
    r = check_answer(ans("Вот вариант.", cards=["9999"]), seen())
    assert not r.ok and any("9999" in e for e in r.errors)


def test_unknown_source_fails():
    r = check_answer(ans("Смотрите источник.", sources=["kb:nope"]), seen())
    assert not r.ok


@pytest.mark.parametrize("text", [
    "Стоимость 2 650 ₽ за узел.",
    "Цена 2650 руб.",
    "Около 130 тыс. рублей.",
    "Итого 132500р.",
    "Цена: $35 за лицензию.",
    "Сумма составит 132 500.",
])
def test_money_in_text_fails(text):
    r = check_answer(ans(text), seen())
    assert not r.ok, text


def test_seen_quantity_and_small_numbers_pass():
    r = check_answer(ans("Для 50 узлов на 1 год есть диапазон 50-99."), seen())
    assert r.ok, r.errors


def test_year_from_seen_name_passes_but_other_year_fails():
    assert check_answer(ans("Есть MDaemon Messaging Server Enterprise 2024."), seen()).ok
    assert not check_answer(ans("Есть MDaemon Messaging Server Enterprise 2025."), seen()).ok


def test_article_in_text_fails():
    assert not check_answer(ans("Артикул KL4863RAQFS подходит."), seen()).ok
    assert not check_answer(ans("Возьмите позицию KL4999XYZ."), seen()).ok
    assert not check_answer(ans("Это ID Store 123456."), seen()).ok


def test_invented_product_name_fails():
    r = check_answer(ans("Также подойдёт ESET NOD32 Business."), seen())
    assert not r.ok and any("eset" in e.lower() for e in r.errors)


def test_invented_cyrillic_name_fails():
    r = check_answer(ans("Можно взять антивирус «Гарда Почта» для серверов."), seen())
    assert not r.ok


def test_client_words_are_allowed():
    r = check_answer(ans("Редакции MDaemon Standard в каталоге нет, есть Enterprise."), seen(),
                     client_text="нужен MDaemon Standard")
    assert r.ok, r.errors


def test_common_words_do_not_trigger():
    text = ("Вы хотите защитить почту и файлы? Какая у вас ОС, Windows или Linux? "
            "Сколько пользователей, нужен ли VPN, СЭД или СУБД? Я передам вопрос менеджеру, НДС уточнит он.")
    r = check_answer(ans(text, quick_replies=["Windows", "Linux"]), seen())
    assert r.ok, r.errors


def test_quick_replies_are_checked_too():
    r = check_answer(ans("Выберите вариант.", quick_replies=["ESET за 3000 руб"]), seen())
    assert not r.ok


def test_cyrillic_spelling_of_seen_vendor_passes():
    assert check_answer(ans("Это продукт Касперского, он в реестре."), seen()).ok


def test_seen_roundtrip():
    s = seen()
    s2 = Seen.from_json(s.to_json())
    assert s2.offer_ids == s.offer_ids and s2.sources == s.sources and s2.vocab == s.vocab


def test_plain_capitalised_russian_words_pass():
    text = "Уточните тип организации:\n- Коммерческая\n- Государственное учреждение\n- Некоммерческая"
    assert check_answer(ans(text, quick_replies=["Коммерческая", "Государственная"]), seen()).ok


def test_brand_like_cyrillic_name_fails():
    assert not check_answer(ans("Подойдёт также МойСклад Про."), seen()).ok
    assert not check_answer(ans("Есть Р7-Офис."), seen()).ok


def test_offer_id_in_text_fails():
    assert not check_answer(ans("Смотрите предложение 1002345."), seen()).ok


# ---- wave 2: juror probes that passed the checker before
def _seen_kes():
    s = Seen()
    s.add_offer("1002", name="Kaspersky Endpoint Security для бизнеса Стандартный 50-99 узлов", article="KL4863RAQFS")
    s.add_words("КриптоПро CSP 5.0")
    return s


def _ans(text, cards=None):
    return {"text": text, "cards": cards or [], "quick_replies": [], "sources": [], "handoff": False}


def test_money_in_words_rejected():
    r = check_answer(_ans("Это обойдётся в пятьдесят пять тысяч рублей."), _seen_kes())
    assert not r.ok and any("словами" in e for e in r.errors)


def test_small_price_next_to_price_word_rejected():
    r = check_answer(_ans("Цена за адрес 999, оформим?"), _seen_kes())
    assert not r.ok and any("999" in e for e in r.errors)
    assert check_answer(_ans("Цена указана для 50 пользователей.", ["1002"]), _seen_kes()).ok
    s = _seen_kes()
    s.add_number(24)
    assert check_answer(_ans("Лицензия со сроком 24 месяца.", ["1002"]), s).ok  # «цен» inside «лицензия»


def test_unseen_version_and_year_rejected():
    s = _seen_kes()
    assert not check_answer(_ans("Подойдёт версия 14.2 для вашей сети."), s).ok
    assert not check_answer(_ans("Есть версия 2027 этого продукта."), s, client_text="есть 2027?").ok
    assert check_answer(_ans("Есть КриптоПро CSP 5.0."), s).ok
    # the client's own year may be repeated in a negative sentence
    assert check_answer(_ans("Версии 2027 в каталоге нет."), s, client_text="нужна версия 2027").ok


def test_client_brand_not_confirmed_as_catalog_fact():
    s = _seen_kes()
    client = "есть Kaspersky Total Fortress Enterprise 2027?"
    bad = check_answer(_ans("Kaspersky Total Fortress Enterprise 2027 есть в каталоге."), s, client_text=client)
    assert not bad.ok and any("Fortress" in e or "Total" in e for e in bad.errors)
    good = check_answer(_ans("Kaspersky Total Fortress Enterprise в каталоге нет. Есть Kaspersky Endpoint Security."),
                        s, client_text=client)
    assert good.ok, good.errors


def test_text_makes_no_claims_about_codes():
    r = check_answer(_ans("Код не совпадает, но позиция верная.", ["1002"]), _seen_kes())
    assert not r.ok and any("кодах" in e for e in r.errors)


def test_card_reference_needs_a_card_and_no_check_elsewhere():
    s = _seen_kes()
    assert not check_answer(_ans("Цену смотрите в карточке."), s).ok
    assert check_answer(_ans("Цена в карточке.", ["1002"]), s).ok
    assert not check_answer(_ans("Цена в карточке, сверьте её там.", ["1002"]), s).ok
    assert not check_answer(_ans("В карточке я не вижу срока.", ["1002"]), s).ok


def test_price_placeholders():
    s = _seen_kes()
    picks = {"1002": {"quantity": 50, "unit_price": "2650", "total": "132500"}}
    assert check_answer(_ans("Да, {{total:1002}} за 1 год.", ["1002"]), s, picks=picks).ok
    assert not check_answer(_ans("Да, {{total:1002}} за 1 год."), s, picks=picks).ok  # a price needs its card
    assert not check_answer(_ans("Да, {{total:9999}} за 1 год."), s, picks=picks).ok
    assert not check_answer(_ans("Да, {{total:1002}} за 1 год.", ["1002"]), s, picks={}).ok


def test_client_name_needs_a_plain_negation():
    s = _seen_kes()
    weak = check_answer(_ans("Отдельной редакции «Standard» в данных не указано."), s, client_text="нужен MDaemon Standard")
    assert not weak.ok
    assert check_answer(_ans("Редакции Standard в каталоге нет."), s, client_text="нужен Standard").ok


def test_vendor_slug_of_a_seen_line_is_known():
    s = Seen()
    s.add_line("drweb/комплексная-защита", "Доктор Веб Комплексная защита", "Доктор Веб")
    assert check_answer(_ans("DrWeb — российский разработчик."), s).ok
