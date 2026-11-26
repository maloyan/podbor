"""The 5 % coupon on paper: unit after coupon x quantity = row total; «Итого» = sum of row totals."""
from decimal import Decimal

import pytest

from app.agent.policy import apply_coupon
from app.agent.render import coupon_row, render_card
from app.kp.kp import KPItem, build_kp, compute_lines, coupon_price, discount_rows

PAIRS = [("2715.29", 50), ("2650", 60), ("1234.57", 7), ("99.99", 3), ("333.33", 13), ("0.10", 9)]


@pytest.mark.parametrize("price,qty", PAIRS)
def test_card_coupon_row_unit_times_quantity(price, qty):
    unit, total = coupon_row(Decimal(price), qty)
    assert unit == apply_coupon(Decimal(price))
    assert total == unit * qty


def test_juror_case_2715_29_x_50():
    unit, total = coupon_row(Decimal("2715.29"), 50)
    assert unit == Decimal("2579.53") and total == Decimal("128976.50")


class _Cat:
    def __init__(self, price):
        self.price = price

    def get_offer(self, oid):
        return {"offer_id": oid, "name": "KES", "price": self.price, "price_unit": "per_unit",
                "url": "https://store.softline.ru/x"}


@pytest.mark.parametrize("price,qty", PAIRS)
def test_render_card_total_after_coupon_matches_unit(price, qty):
    total = str(Decimal(price) * qty)
    card = render_card(_Cat(price), "1", {"1": {"quantity": qty, "total": total}}, coupon="STORE5")
    assert Decimal(card["price_after_coupon"]) * qty == Decimal(card["total_after_coupon"])


@pytest.mark.parametrize("price,qty", PAIRS)
def test_kp_coupon_price_same_as_card(price, qty):
    assert coupon_price(Decimal(price), Decimal(5)) == apply_coupon(Decimal(price))


def test_kp_total_after_coupon_is_sum_of_rows(tmp_path):
    items = [KPItem(f"A{i}", "Позиция", q, Decimal(p)) for i, (p, q) in enumerate(PAIRS)]
    lines, total, _ = compute_lines(items)
    amount, after = discount_rows(total, {"percent": 5}, lines=lines)
    expect = sum((apply_coupon(Decimal(p)) * q for p, q in PAIRS), Decimal("0.00"))
    assert after == expect and amount == total - expect
    res = build_kp(items, client_name=None, payment_terms=None, delivery_term=None, valid_until=None,
                   out_dir=str(tmp_path), discount={"percent": 5, "code": "X"})
    assert res.total == expect


def test_kp_single_juror_line(tmp_path):
    res = build_kp([KPItem("A1", "KES", 50, Decimal("2715.29"))], client_name=None, payment_terms=None,
                   delivery_term=None, valid_until=None, out_dir=str(tmp_path), discount={"percent": 5})
    assert res.total == Decimal("128976.50")
