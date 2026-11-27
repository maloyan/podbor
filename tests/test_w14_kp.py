"""Wave 14, round R05 item 7: КП customer line and payment terms."""
from __future__ import annotations

from app.kp import kp as kpmod
from app.kp.requisites import clean_company, customer_line, validate


def test_company_name_loses_the_trailing_label_words():
    assert clean_company("ООО Ромашка ИНН") == "ООО Ромашка"
    assert clean_company("ООО Ромашка, ИНН, КПП:") == "ООО Ромашка"
    assert clean_company("ООО «Ромашка»") == "ООО «Ромашка»"
    assert clean_company("ООО Инновации") == "ООО Инновации"  # a name that merely starts like a label


def test_customer_line_has_one_inn():
    req, errs = validate("ООО Ромашка ИНН", "7707083893", "770701001")
    assert not errs
    line = customer_line(req)
    assert line == "Заказчик: ООО Ромашка, ИНН 7707083893, КПП 770701001"
    assert line.count("ИНН") == 1


def test_prepayment_without_a_source_is_not_printed():
    assert kpmod.payment_line("100% предоплата") == "Условия оплаты: уточнит менеджер."
    assert kpmod.payment_line("100 % предоплата") == "Условия оплаты: уточнит менеджер."
    assert kpmod.payment_line(None) == "Условия оплаты: уточнит менеджер."
    assert kpmod.payment_line("оплата в течение 5 дней") == "Условия оплаты: оплата в течение 5 дней."
