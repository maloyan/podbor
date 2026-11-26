from app.catalog.russian import is_russian, russian_info, vendor_table
from tests.fixtures.catalog_fixtures import feed_vendors  # noqa: F401

RUS = [
    "«Лаборатория Касперского»", "Доктор Веб", "Группа Астра", "РЕД СОФТ", "BaseALT", "МойОфис",
    "АО «Р7»", "Код безопасности", "КриптоПро", "Positive Technologies", "Киберпротект",
    "1С-Битрикс", "СКБ Контур", "Яндекс", "VK Tech", "Аладдин Р.Д.", "С-Терра СиЭсПи",
    "UserGate", "Нанософт Разработка", "АСКОН",
]


def test_known_russian_vendors_confirmed_with_source():
    for v in RUS:
        ok, src = is_russian(v, "Антивирусы и безопасность", {})
        assert ok, v
        assert src and "российский вендор" in src and ".yaml" not in src


def test_foreign_and_unknown_not_confirmed():
    for v in ["Программы и лицензии Microsoft Corporation", "Zoho Corporation Pvt. Ltd.", "MDaemon Technologies, Ltd.", "Nobody Ltd"]:
        assert is_russian(v, "Сеть и интернет / Почтовые серверы", {}) == (False, None)


def test_registry_param_wins():
    ok, src, url = russian_info("Nobody", None, {"Номер записи в реестре отечественного ПО": ["369"]})
    assert ok and src == "Запись № 369 в реестре российского ПО"
    assert url == "https://reestr.digital.gov.ru/reestr/?PROD_REESTR_NUM=369"


def test_vendor_source_is_a_sentence_with_a_registry_search_url():
    ok, src, url = russian_info("«Лаборатория Касперского»", "Антивирусы и безопасность / Антивирусы для организаций", {})
    assert ok
    assert src == "Лаборатория Касперского — российский вендор (перечень поставщика; номера записи в реестре российского ПО в фиде нет)"
    assert url == "https://reestr.digital.gov.ru/reestr/?PROD_NAME=Kaspersky"


def test_registry_none_value_ignored():
    assert is_russian("Nobody", None, {"Номер записи в реестре отечественного ПО": ["другое или отсутствует"]}) == (False, None)


def test_import_category():
    ok, src = is_russian("Nobody", "Офисные программы / Российское офисное ПО (Импортозамещение)", {})
    assert ok and "Импортозамещение" in src


def test_table_vendors_exist_in_feed_vendor_list(feed_vendors):
    missing = [v for v in vendor_table() if v not in feed_vendors]
    assert not missing, missing
