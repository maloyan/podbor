"""Wave 16, juror round R06 item 4: text glitches (a cut variants list, a КП offer after the КП)."""
from __future__ import annotations

from app.agent import compose
from app.agent.loop import KP_OFFER_ASK_RE

NAMES = ["Доктор Веб Комплексная защита + Центр управления на 1 год на 50 ПК",
         "Kaspersky Total Security для бизнеса, 50 узлов"]


def test_header_with_one_number_is_rebuilt_from_cards():
    out = compose.fix_variant_list("Под вашу задачу есть два варианта: 1.", NAMES)
    assert "1. Доктор Веб" in out and "2. Kaspersky" in out


def test_list_with_one_cut_item_is_rebuilt():
    text = ("Подобрал два варианта под вашу задачу:\n• Доктор Веб Комплексная защита на 50 ПК —, закрывает почту.\n"
            "Какой вариант вам подходит?")
    out = compose.fix_variant_list(text, NAMES)
    assert "2. Kaspersky" in out and out.rstrip().endswith("Какой вариант вам подходит?") and "—," not in out


def test_full_list_stays():
    text = "Два варианта:\n1. Доктор Веб на 50 ПК, почта и файлы.\n2. Kaspersky Total Security, 50 узлов.\nКакой берём?"
    assert compose.fix_variant_list(text, NAMES) == text


def test_bare_header_with_no_cards_is_a_sentence():
    assert compose.fix_variant_list("Есть два варианта:", []) == "Есть два варианта."


def test_kp_offer_ask_regex():
    for s in ["Оформить черновик КП?", "Подготовить КП на эту позицию?", "Сделать КП?"]:
        assert KP_OFFER_ASK_RE.search(s), s
    assert not KP_OFFER_ASK_RE.search("Черновик КП готов: итого 80 818,40 ₽.")
