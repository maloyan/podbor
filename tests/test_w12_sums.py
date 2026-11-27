"""Wave 12, batch 2 item A: an amount in the text is bound to the product named next to it.

Offers are real feed data (record 101699: КриптоПро CSP 5.0 perpetual 410137 3 700 ₽, Secret Net LSP 503834 8 977 ₽);
the texts are paraphrases of the observed answers."""
from __future__ import annotations

from app.agent import sums

CP = {"offer_id": "410137", "name": "КриптоПро CSP (бессрочная лицензия СКЗИ КриптоПро CSP 5.0), на одном рабочем месте",
      "article": "СF-50000", "price": "3 700", "quantity": 8, "covers": 8, "total": "29 600"}
LSP = {"offer_id": "503834", "name": "Код безопасности Secret Net LSP 1.12 (постоянная защита), бессрочная",
       "article": "SNLSP1.x-BL3-NS-SP1Y", "price": "8 977", "quantity": 7, "covers": 7, "total": "62 839"}
CARDS = [CP, LSP]


def test_record_101699_lsp_with_the_cryptopro_price_is_cut():
    text = "Secret Net LSP 1.12, 7 шт. — 3 700 ₽. КриптоПро CSP 5.0, 8 шт. — 29 600 ₽."
    out = sums.clean_money(text, CARDS)
    assert "3 700" not in out
    assert "29 600" in out


def test_swapped_prices_of_two_products_are_cut():
    text = "КриптоПро CSP 5.0: 8 977 ₽ за место. Secret Net LSP: 3 700 ₽ за место."
    out = sums.clean_money(text, CARDS)
    assert "8 977" not in out and "3 700" not in out


def test_right_prices_stay():
    text = "КриптоПро CSP 5.0: 3 700 ₽ за место, 8 шт. — 29 600 ₽. Secret Net LSP: 8 977 ₽, 7 шт. — 62 839 ₽. Итого 92 439 ₽."
    assert sums.clean_money(text, CARDS) == text


def test_amount_next_to_a_product_with_no_card_is_cut():
    text = "Kaspersky Endpoint Security обойдётся в 3 700 ₽. КриптоПро CSP 5.0 — 3 700 ₽."
    out = sums.clean_money(text, CARDS)
    assert "Kaspersky" not in out
    assert "КриптоПро CSP 5.0 — 3 700 ₽" in out


def test_total_stated_for_the_wrong_row_is_cut():
    text = "КриптоПро CSP 5.0 × 8 — 62 839 ₽."
    assert "62 839" not in sums.clean_money(text, CARDS)


def test_two_products_in_one_sentence_bind_by_position():
    ok = "КриптоПро CSP 5.0 за 29 600 ₽ и Secret Net LSP за 62 839 ₽."
    assert sums.clean_money(ok, CARDS) == ok
    bad = "КриптоПро CSP 5.0 за 62 839 ₽ и Secret Net LSP за 29 600 ₽."
    assert sums.clean_money(bad, CARDS) == ""


def test_count_next_to_a_named_product_is_its_card_quantity():
    text = "Secret Net LSP, 8 шт. — 62 839 ₽."
    assert sums.clean_money(text, CARDS) == ""
