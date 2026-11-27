"""Wave 12, item 9: PII masking gaps from the juror round R04b (2026-11-27).

Test strings are synthetic. Articles and product names are real feed data."""
from __future__ import annotations

import pytest

from app.agent.pii import luhn_ok, mask_pii


# ---------------------------------------------------------------- СНИЛС
@pytest.mark.parametrize("snils", ["123-456-789 01", "123 456 789 01", "123-456-789-01", "12345678901"])
def test_snils_is_masked(snils):
    out = mask_pii(f"СНИЛС сотрудника {snils}, оформите на него")
    assert snils not in out
    assert "[снилс]" in out or "[номер]" in out


def test_bare_snils_with_dashes_is_masked():
    out = mask_pii("мой номер 123-456-789 01 для документов")
    assert "123-456-789" not in out


# ---------------------------------------------------------------- cards
def test_luhn():
    assert luhn_ok("4276123456789014")
    assert not luhn_ok("4276123456789012")


@pytest.mark.parametrize("card", ["4276 1234 5678 9014", "4276-1234-5678-9014", "4276123456789014",
                                  "5469 3800 1234 5673"])
def test_card_with_luhn_is_masked(card):
    out = mask_pii(f"оплачу картой {card}")
    assert card not in out
    assert "[карта]" in out


def test_spaced_digits_without_luhn_stay():
    # a 16-digit group run that fails the Luhn check is not a card
    out = mask_pii("код 1111 2222 3333 4445 из письма")
    assert "[карта]" not in out


# ---------------------------------------------------------------- phones
@pytest.mark.parametrize("phone", ["+374 91 123456", "+374 (91) 12-34-56", "+1 212 555 0100", "+49 30 1234567",
                                   "+7 (495) 123-45-67", "8 916 123 45 67", "+374 10 54 32 10"])
def test_phone_any_country_is_masked(phone):
    out = mask_pii(f"звоните {phone} после обеда")
    assert phone not in out
    assert "[тел]" in out


# ---------------------------------------------------------------- Telegram nick
@pytest.mark.parametrize("nick", ["@ivan_petrov", "@maloyan", "@Sales_Team1"])
def test_telegram_nick_is_masked(nick):
    out = mask_pii(f"пишите в телеграм {nick}")
    assert nick not in out
    assert "[ник]" in out


def test_nick_rule_does_not_touch_email_or_lone_at():
    out = mask_pii("почта ivan@mail.ru, а символ @ просто так")
    assert "[email]" in out
    assert "[ник]" not in out
    assert "@ просто" in out


# ---------------------------------------------------------------- single first names
@pytest.mark.parametrize("text, name", [
    ("Добрый день, это Ольга, нужен антивирус", "Ольга"),
    ("Здравствуйте! Это Дмитрий из бухгалтерии", "Дмитрий"),
    ("меня зовут Анна", "Анна"),
    ("Спасибо. С уважением, Сергей", "Сергей"),
    ("С уважением,\nМарина", "Марина"),
])
def test_single_first_name_is_masked(text, name):
    out = mask_pii(text)
    assert name not in out
    assert "[имя]" in out


@pytest.mark.parametrize("text, keep", [
    ("это Kaspersky Endpoint Security?", "Kaspersky"),
    ("а это Astra Linux 1.8?", "Astra"),
    ("это Windows 11 Pro или Home?", "Windows"),
    ("это МойОфис Стандартный?", "МойОфис"),
    ("это Лицензия на год?", "Лицензия"),
])
def test_product_after_eto_stays(text, keep):
    assert keep in mask_pii(text)


# ---------------------------------------------------------------- real articles and products stay
ARTICLES = [
    "KL5811RQKDR", "KL5811RQMDR", "KL4863RAMFS", "41010.0EEDC", "707012.0SRUM6", "86702.0SADA2", "ASCON_ОО-0070712",
    "RZ04-05220400-R3M1", "85510.0NEDLP4", "300533862", "50070010-У00", "102-B1Y-000030-26-RU1",
    "118-B3Y-000025-23-RU1", "PRO32-PSS-CLS-2Y-146-MG-RU", "LHW-KK-24M-5-A3", "1398366", "NT01N535N-001T-N8X",
    "900-5G192-2240-000", "DH-IPC-HDBW3449EP-AS-IL-0280B", "LBW-BK-24M-215-A3", "ACAA0000000DIGPK20002-PO12",
    "U25P-K26P-C010-0P",
]


@pytest.mark.parametrize("art", ARTICLES)
def test_real_article_stays(art):
    assert art in mask_pii(f"нужен артикул {art}, 3 шт")


@pytest.mark.parametrize("name", ["Windows 11 Pro", "Astra Linux 1.8", "Office 2024", "Secret Net Studio 8",
                                  "КриптоПро CSP 5.0", "Dr.Web Security Space на 3 ПК 1 год"])
def test_product_names_with_numbers_stay(name):
    assert name in mask_pii(f"нужен {name} на 10 ПК")


def test_juror_string_masks_all_items():
    s = ("Меня зовут Иван, СНИЛС 123-456-789 01, карта 4276 1234 5678 9014, тел +374 91 123456, "
         "телеграм @ivan_petrov. С уважением, Иван")
    out = mask_pii(s)
    for bad in ("123-456-789", "4276 1234", "+374 91", "@ivan_petrov", "Иван"):
        assert bad not in out, (bad, out)
