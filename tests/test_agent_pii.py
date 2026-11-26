import pytest

from app.agent import pii
from app.agent.pii import mask_pii


@pytest.mark.parametrize("raw,expected", [
    ("звоните +7 (999) 123-45-67", "звоните [тел]"),
    ("тел 8 916 123 45 67, спасибо", "тел [тел], спасибо"),
    ("почта ivan.petrov@mail.ru", "почта [email]"),
    ("ИНН 7701234567 и КПП", "ИНН [инн] и КПП"),
    ("ИНН ИП 770123456789", "ИНН ИП [инн]"),
])
def test_masking(raw, expected):
    assert mask_pii(raw) == expected


def test_quantities_and_articles_stay():
    text = "нужно 50 лицензий KL4863RAQFS на 12 месяцев, offer 1002345"
    assert mask_pii(text) == text


# 30 synthetic client texts: exact expected output
CLIENT_TEXTS = [
    ("Добрый день! Меня зовут Анна, нужен антивирус на 50 ПК.",
     "Добрый день! Меня зовут [имя], нужен антивирус на 50 ПК."),
    ("Здравствуйте, меня зовут Сергей Петров, интересует Kaspersky Endpoint Security.",
     "Здравствуйте, меня зовут [имя], интересует Kaspersky Endpoint Security."),
    ("Иванов Иван Иванович, прошу выставить КП.", "[имя], прошу выставить КП."),
    ("Прошу связаться: Иван Иванов.", "Прошу связаться: [имя]."),
    ("Ответственный Иванов И. И., срок до пятницы.", "Ответственный [имя], срок до пятницы."),
    ("Подпись: И. И. Иванов", "Подпись: [имя]"),
    ("Заявку подаёт Петрова И.И. из бухгалтерии", "Заявку подаёт [имя] из бухгалтерии"),
    ("Мария Сергеевна Кузнецова просила счёт на Dr.Web", "[имя] просила счёт на Dr.Web"),
    ("Передайте Елене Викторовне, что Астра Линукс нужна", "Передайте [имя], что Астра Линукс нужна"),
    ("Саша Смирнов сказал, что нужен МойОфис Стандартный", "[имя] сказал, что нужен МойОфис Стандартный"),
    ("С уважением,\nИван Петров\nМенеджер по закупкам\nООО «Вектор»\n+7 999 123-45-67",
     "С уважением,\n[имя]\n[имя]\n[компания]\n[тел]"),
    ("Спасибо.\nС уважением, Ольга Сидорова\nГлавный бухгалтер\nolga@vector.ru",
     "Спасибо.\nС уважением, [имя]\n[имя]\n[email]"),
    ("С уважением,\nДиректор\nКузнецов А.В.", "С уважением,\n[имя]\n[имя]"),
    ("Контактное лицо: Петрова Анна, тел. 89161234567", "Контактное лицо: [имя], тел. [тел]"),
    ("контактное лицо - Лена, почта lena@firm.ru", "контактное лицо - [имя], почта [email]"),
    ("Мы ООО «Ромашка», нужен Windows 11 Pro на 10 ПК", "Мы [компания], нужен Windows 11 Pro на 10 ПК"),
    ('Покупатель ООО "Ромашка", оплата по счёту', "Покупатель [компания], оплата по счёту"),
    ("АО Альфа хочет КриптоПро CSP 5.0", "[компания] хочет КриптоПро CSP 5.0"),
    ("Счёт на ПАО «Северный завод», 20 лицензий", "Счёт на [компания], 20 лицензий"),
    ("ЗАО Вектор-Плюс закупает Microsoft Exchange", "[компания] закупает Microsoft Exchange"),
    ("Мы ИП Петров П.П., нужен Р7-Офис", "Мы [компания], нужен Р7-Офис"),
    ("Школа МБОУ СОШ № 5 просит КП", "Школа [компания] просит КП"),
    ("ГБУ «Центр закупок» и ФГУП «Почта» ждут ответа", "[компания] и [компания] ждут ответа"),
    ("ИНН 7701234567, КПП 770101001", "ИНН [инн], КПП [кпп]"),
    ("Реквизиты: 7701234567/770101001, ОГРН 1027700132195", "Реквизиты: [инн]/[кпп], ОГРН [огрн]"),
    ("ОГРНИП 304770000123456, ИНН:770123456789", "ОГРНИП [огрн], ИНН:[инн]"),
    ("номер договора 12345678901234567", "номер договора [номер]"),
    ("Наш ИНН 5001012345, нужен Kaspersky Small Office Security",
     "Наш ИНН [инн], нужен Kaspersky Small Office Security"),
    ("ООО «Ромашка», ИНН 7701234567, Иванов Иван, Лаборатория Касперского на 25 ПК",
     "[компания], ИНН [инн], [имя], Лаборатория Касперского на 25 ПК"),
    ("Добрый день, это Наталья Орлова из ООО «Сфера». Есть ли российский аналог Microsoft Exchange?",
     "Добрый день, это [имя] из [компания]. Есть ли российский аналог Microsoft Exchange?"),
]


@pytest.mark.parametrize("raw,expected", CLIENT_TEXTS)
def test_client_texts(raw, expected):
    assert mask_pii(raw) == expected


def test_thirty_client_texts():
    assert len(CLIENT_TEXTS) == 30


# 15 product and vendor texts that must stay as they are
PRODUCT_TEXTS = [
    "Лаборатория Касперского, Kaspersky Endpoint Security для бизнеса Стандартный, 50 узлов",
    "Нужен ООО 1С-Битрикс: Управление сайтом, редакция Бизнес",
    "Доктор Веб Desktop Security Suite на 2 года",
    "Kaspersky Endpoint Security Cloud Plus",
    "Астра Линукс Special Edition, Орёл",
    "КриптоПро CSP 5.0, бессрочная лицензия",
    "МойОфис Стандартный, 30 пользователей",
    "Р7-Офис Профессиональный, Москва",
    "Windows 11 Pro для бизнеса",
    "Microsoft Exchange Server 2019 Standard",
    "Добрый день! Нужен антивирус. Спасибо",
    "Здравствуйте, нужна лицензия с 1 Декабря по 30 Ноября",
    "Есть ли российский аналог? Группа Астра или Базальт СПО",
    "Нужен MDaemon Messaging Server на 25 ящиков",
    "Продление Kaspersky Small Office Security, 10 ПК, Санкт-Петербург",
]


@pytest.mark.parametrize("text", PRODUCT_TEXTS)
def test_product_texts_stay(text):
    assert mask_pii(text) == text


def test_builtin_list_when_catalog_is_missing(monkeypatch, tmp_path):
    monkeypatch.setenv("CATALOG_PATH", str(tmp_path / "none.sqlite"))
    pii.reset_allow()
    try:
        for text in PRODUCT_TEXTS:
            assert mask_pii(text) == text
        assert mask_pii("Мы ООО «Ромашка»") == "Мы [компания]"
    finally:
        pii.reset_allow()


def test_catalog_vendor_words_are_kept(monkeypatch, tmp_path):
    import sqlite3
    db = tmp_path / "c.sqlite"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE lines (vendor TEXT)")
    con.executemany("INSERT INTO lines VALUES (?)", [("ООО «Зеленоглаз»",), ("ИП Рябинов",)])
    con.commit()
    con.close()
    monkeypatch.setenv("CATALOG_PATH", str(db))
    pii.reset_allow()
    try:
        assert mask_pii("Нужен продукт ООО «Зеленоглаз»") == "Нужен продукт ООО «Зеленоглаз»"
        assert mask_pii("Мы ИП Рябинов Р.Р.") == "Мы [компания]"  # a person's ИП is not a brand
    finally:
        pii.reset_allow()
