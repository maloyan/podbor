"""Wave 12, item 2: every phrase of the card reason line has a truth test against catalog data.

Offers are real feed data (ids, names, price units); client texts are paraphrases."""
from __future__ import annotations

import pytest

from app.agent import why
from app.agent.tools import covers_text

OFFICE = {"offer_id": "473582", "name": "Microsoft Office для дома и бизнеса 2024, Электронная лицензия на 1 ПК, "
          "бессрочная", "price_unit": "per_unit", "band_unit": "units"}
CRYPTO = {"offer_id": "410137", "name": "КриптоПро CSP (бессрочная лицензия СКЗИ КриптоПро CSP 5.0), на одном "
          "рабочем месте", "price_unit": "per_unit", "band_unit": "units"}
DRWEB50 = {"offer_id": "229556", "name": "Доктор Веб Комплексная защита + Центр управления на 1 год на 50 ПК",
           "price_unit": "per_pack", "pack_size": 50, "band_unit": "users"}


def test_per_unit_licence_never_gets_pack_phrase():
    assert why.pack_phrase(OFFICE, {"covers": 5, "quantity": 5, "coverage": "exact"}) is None
    assert why.pack_phrase(CRYPTO, {"covers": 3, "quantity": 3, "coverage": "exact"}) is None


def test_real_pack_gets_exact_phrase_with_own_unit_word():
    assert why.pack_phrase(DRWEB50, {"covers": 50, "quantity": 1, "coverage": "exact"}) == "пакет ровно на 50 ПК"
    assert why.pack_phrase(DRWEB50, {"covers": 50, "quantity": 1, "coverage": "reserve"}) == \
        "пакет на 50 ПК, с запасом"
    assert why.pack_phrase(DRWEB50, {"covers": 50, "quantity": 1}) is None


def test_cheaper_only_on_strictly_lower_total_and_names_difference():
    cards = [{"offer_id": "5317", "total": "20204.60"}, {"offer_id": "228690", "total": "20204.60"},
             {"offer_id": "4982", "total": "33182.10"}]
    assert why.cheaper_phrase("5317", cards) is None
    assert why.cheaper_phrase("228690", cards) is None
    assert why.cheaper_phrase("4982", cards) is None
    two = [{"offer_id": "a", "total": "18414"}, {"offer_id": "b", "total": "29466"}]
    assert why.cheaper_phrase("a", two) == "на 11 052 ₽ дешевле другого варианта"
    assert why.cheaper_phrase("b", two) is None


def test_covers_text_unit_comes_from_offer_name():
    # the feed band unit says «users», the name says «50 ПК»: the КП and the card say «ПК»
    assert covers_text(DRWEB50, {"covers": 50}) == "пакет на 50 ПК"


# ---------------------------------------------------------------- item 3: the client's counts per unit kind

from tests.test_agent_wave8 import W8Catalog, ctx_for  # noqa: E402
from app.agent import tools as T  # noqa: E402

KSOS = {"offer_id": "503615", "name": "Kaspersky Small Office Security лицензия для ПК, мобильных устройств и файловых "
        "серверов, own VPN, fixed-date на 2 года", "unit_kind": "device", "price_unit": "per_unit"}
KTSB = {"offer_id": "5064", "name": "Kaspersky Total Security для бизнеса базовая лицензия на 1 год по количеству узлов",
        "unit_kind": "node", "price_unit": "per_unit"}
OFFICE_W = {**OFFICE, "unit_kind": "workstation"}


def test_client_counts_per_kind():
    assert T.client_counts("бессрочная KSOS на 10 ПК и 1 файловый сервер") == {"workstation": 10, "server": 1}
    assert T.client_counts("нужно на 22 ПК + 2 сервера") == {"workstation": 22, "server": 2}
    assert T.client_counts("22 рабочих станции и два файловых сервера") == {"workstation": 22, "server": 2}


def test_line_that_licenses_pcs_and_servers_counts_the_sum():
    ctx = ctx_for(W8Catalog(), "бессрочная KSOS на 10 ПК и 1 файловый сервер")
    assert T.unit_quantity(ctx, KSOS, 10) == (11, False)
    ctx = ctx_for(W8Catalog(), "антивирус на 22 ПК + 2 сервера")
    assert T.unit_quantity(ctx, KTSB, 22) == (24, False)
    assert T.unit_quantity(ctx, KTSB, 24) == (24, False)


def test_workstation_only_licence_keeps_the_pc_count():
    ctx = ctx_for(W8Catalog(), "офис на 22 ПК + 2 сервера")
    assert T.unit_quantity(ctx, OFFICE_W, 24) == (22, False)


def test_sum_of_counts_is_a_client_number():
    assert T.client_number_set(["на 22 ПК + 2 сервера"]) >= {"22", "2", "24"}


# ---------------------------------------------------------------- batch 3 item M: the per-seat count reaches the card

from app.agent import prefetch as PF  # noqa: E402

CP_YEAR = {"offer_id": "411620", "name": "КриптоПро CSP (годовая лицензия СКЗИ КриптоПро CSP 5.0), на одном рабочем "
           "месте", "unit_kind": "workstation", "price_unit": "per_unit"}
CP_PERP = {"offer_id": "410137", "name": "КриптоПро CSP (бессрочная лицензия СКЗИ КриптоПро CSP 5.0), на одном рабочем "
           "месте", "unit_kind": "workstation", "price_unit": "per_unit"}
LSP = {"offer_id": "503834", "name": "Код безопасности Secret Net LSP 1.12 (постоянная защита), бессрочная",
       "unit_kind": "unknown", "price_unit": "per_unit"}


def test_licence_unit_one_is_not_the_count():
    assert PF.client_quantity("КриптоПро CSP 5.0 годовая на 1 место, 3 штуки") == 3


def test_count_for_offer_in_a_two_product_phrase():
    t = "в списке ошибка: 7 шт Secret Net постоянная защита, КриптоПро 5.0 бессрочная 8 шт"
    assert T.count_for_offer(t, CP_PERP["name"]) == 8
    assert T.count_for_offer(t, LSP["name"]) == 7
    assert T.count_for_offer("КриптоПро CSP 5.0 годовая на 1 место, 3 штуки", CP_YEAR["name"]) == 3


def test_unit_quantity_takes_the_per_product_count():
    ctx = ctx_for(W8Catalog(), "КриптоПро CSP 5.0 годовая на 1 место, 3 штуки")
    assert T.unit_quantity(ctx, CP_YEAR, 1) == (3, False)
    ctx = ctx_for(W8Catalog(), "в списке ошибка: 7 шт Secret Net постоянная защита, КриптоПро 5.0 бессрочная 8 шт")
    assert T.unit_quantity(ctx, CP_PERP, 1) == (8, False)
    assert T.unit_quantity(ctx, LSP, 1) == (7, False)


# ---------------------------------------------------------------- item 10: a corrected slot replaces the old one

from app.agent.codeflow import client_facts  # noqa: E402


@pytest.mark.parametrize("text,key,val", [
    ("нет, давайте бюджет до 50 тысяч", "budget", 50000),
    ("under 30k rub", "budget", 30000),
    ("budget 30k", "budget", 30000),
    ("не 50, а 30 тысяч", "budget", 30000),
    ("не 10, а 25, 2 года, только Kaspersky", "quantity", 25),
    ("лучше 15 компьютеров", "quantity", 15),
    ("бюджет 1,5 млн", "budget", 1500000),
])
def test_correction_values(text, key, val):
    assert client_facts(text).get(key) == val
