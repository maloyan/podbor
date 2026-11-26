import pytest

from app.agent.pii import mask_pii


@pytest.mark.parametrize("raw,expected", [
    ("звоните +7 (999) 123-45-67", "звоните [тел]"),
    ("тел 8 916 123 45 67, спасибо", "тел [тел], спасибо"),
    ("почта ivan.petrov@mail.ru", "почта [email]"),
    ("ИНН 7701234567 и КПП", "ИНН [номер] и КПП"),
    ("ИНН ИП 770123456789", "ИНН ИП [номер]"),
])
def test_masking(raw, expected):
    assert mask_pii(raw) == expected


def test_quantities_and_articles_stay():
    text = "нужно 50 лицензий KL4863RAQFS на 12 месяцев, offer 1002345"
    assert mask_pii(text) == text
