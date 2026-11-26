from app.catalog import names as N

KES = "Kaspersky Endpoint Security для бизнеса Стандартный базовая лицензия на 1 год. Количество узлов"
KES_RENEW = "Kaspersky Endpoint Security для бизнеса Стандартный, продление лицензии KL4863RASFR на 1 год по количеству узлов"
MD = "MDaemon Technologies, Ltd. MDaemon Messaging Server (лицензия с подпиской на обновления на 1 год), 50 пользователей"
MD_REN = "MDaemon Technologies, Ltd. MDaemon (продление Expired на 3 года), 10 пользователей"
DRW = "Доктор Веб Комплексная защита, без компонентов на 1 год на 10 ПК"
ASTRA = "Сертификат техподдержки на ОС «Astra Linux Special Edition» для 64-х разрядной платформы на базе п/а x86-64, вариант"


def test_stem_kes_cuts_licence_part():
    assert N.product_stem(KES, "«Лаборатория Касперского»") == "Kaspersky Endpoint Security для бизнеса Стандартный"
    assert N.product_stem(KES_RENEW, "«Лаборатория Касперского»") == "Kaspersky Endpoint Security для бизнеса Стандартный"


def test_stem_strips_vendor_prefix_and_bracket():
    assert N.product_stem(MD, "MDaemon Technologies, Ltd.") == "MDaemon Messaging Server"
    assert N.product_stem(MD_REN, "MDaemon Technologies, Ltd.") == "MDaemon"
    assert N.product_stem(DRW, "Доктор Веб") == "Комплексная защита"


def test_stem_uses_quoted_product_when_name_starts_with_kind():
    assert N.product_stem(ASTRA, "Группа Астра") == "Astra Linux Special Edition"


def test_license_kind():
    assert N.license_kind(KES, {}) == "new"
    assert N.license_kind(KES_RENEW, {}) == "renewal"
    assert N.license_kind(MD, {}) == "new"
    assert N.license_kind(MD_REN, {}) == "renewal"
    assert N.license_kind("KES Стандартный Cross-grade на лицензию на 1 год", {}) == "crossgrade"
    assert N.license_kind(ASTRA, {}) == "support"
    assert N.license_kind("Альт Сервер 11 (обновление бессрочной лицензии)", {}) == "upgrade"


def test_term_and_org():
    assert N.term_months(KES, {}) == 12
    assert N.term_months(MD_REN, {}) == 36
    assert N.term_months("X (бессрочная лицензия)", {}) == 0
    assert N.term_months("X", {"Срок действия": ["24 мес."]}) == 24
    assert N.term_months("X", {"Срок действия": ["Не определено"]}) is None
    assert N.org_type("KES лицензия для академических учреждений", {}) == "academic"
    assert N.org_type(KES, {"Тип организации": ["Коммерческая"]}) == "commercial"


def test_bands_repeated_node_params_give_per_unit():
    p = {"К-во узлов": ["15", "16", "17", "18", "19"]}
    b = N.bands(KES, p, "Кол-во от 15 до 19 шт. ", "")
    assert (b.band_from, b.band_to, b.price_unit) == (15, 19, "per_unit")
    assert (b.qty_min, b.qty_max) == (15, 19)


def test_bands_pack_by_users_param():
    b = N.bands(MD, {"К-во пользователей до": ["50"]}, "", "Минимальная покупка: от 1 шт.")
    assert b.price_unit == "per_pack" and b.band_to == 50 and b.pack_size == 50


def test_bands_pack_from_name():
    b = N.bands(DRW, {}, "Кол-во от 1 до 1 шт. ", "")
    assert b.price_unit == "per_pack" and b.pack_size == 10


def test_display_name_for_cut_name():
    d = N.display_name("Foo Bar (лицензия), Профессиональный,", term=12, band="до 5 пользователей", edition_=None)
    assert not d.endswith(",")
    assert "1 год" in d and "до 5 пользователей" in d


def test_stem_without_quotes_drops_leading_kind_words():
    n = "Сертификат техподдержки на ОС Astra Linux Special Edition для 64-х разрядной платформы на базе п/а x86-64, вариант"
    assert N.product_stem(n, "Группа Астра") == "Astra Linux Special Edition"


def test_bands_quantity_range_without_nodes_is_per_unit():
    b = N.bands("Adobe Acrobat Pro (подписка), версия", {}, "Кол-во от 10 до 49 шт.", "")
    assert (b.price_unit, b.band_from, b.band_to, b.band_unit) == ("per_unit", 10, 49, "units")


def test_bands_range_wider_than_one_is_per_unit_even_with_a_number_in_the_name():
    # docs/PRICE_UNIT.md: a quantity range wider than 1 is a per-seat band on every checked shop page
    # (Norton 50..99, SPAMfighter «К-во пользователей: 10» with 10..24). No real offer is a pack inside a range.
    b = N.bands("Dr.Web Security Space (лицензия на 1 год), 3 ПК", {}, "Кол-во от 1 до 5 шт.", "")
    assert (b.price_unit, b.band_from, b.band_to, b.pack_size) == ("per_unit", 1, 5, None)
    b = N.bands("SPAMfighter Exchange (лицензия на 3 года),", {"К-во пользователей до": ["10"]}, "",
                "К-во пользователей: 10 • Минимальная покупка: от 10 до 24 шт.")
    assert (b.price_unit, b.band_from, b.band_to, b.band_unit) == ("per_unit", 10, 24, "users")


def test_bands_open_quantity_one_pc_is_per_unit():
    # Visio «на 1 ПК», «Минимальная покупка: от 1 шт.»: the page allows 1..9999, price «₽/шт».
    b = N.bands("Microsoft Visio Standard 2024, электронная лицензия на 1 ПК, бессрочная", {}, "",
                "Платформа: Windows • Минимальная покупка: от 1 шт.")
    assert (b.price_unit, b.pack_size, b.qty_min, b.qty_max) == ("per_unit", None, 1, None)


def test_bands_hardware_without_notes_is_per_unit():
    b = N.bands("Актив «Рутокен ЭЦП», Rutoken (смарт-карта), 3.0", {}, "", "")
    assert (b.price_unit, b.qty_min, b.qty_max) == ("per_unit", 1, None)


def test_buyer_from_description_and_param():
    assert N.buyer({"Пользователь": ["Юрлицо"]}, "Тип клиента: юрлицо • Минимальная покупка: от 1 шт.") == "legal"
    assert N.buyer({"Пользователь": ["Физлицо"]}, "") == "private"
    assert N.buyer({"Пользователь": ["Юрлицо", "Физлицо"]}, "") == "any"
    assert N.buyer({"Пользователь": ["НКО"]}, "") == "legal"
    assert N.buyer({"Пользователь": ["не определено"]}, "") is None


def test_line_title_cleaning():
    assert N.line_title("CommuniGate Systems CommuniGate Pro", "АО «СБК»") == "CommuniGate Pro"
    assert N.line_title("ООО «Мультифактор» Multifactor в режиме SaaS", "MULTIFACTOR") == "Multifactor в режиме SaaS"
    assert N.line_title("Комплексная защита", "Доктор Веб") == "Доктор Веб Комплексная защита"
