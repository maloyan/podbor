"""Tests for the КП draft PDF (module D). No network."""
import re
from datetime import date
from decimal import Decimal

import pytest
from pypdf import PdfReader

from app.kp.kp import KPItem, KPResult, build_kp, format_money

D = Decimal


def _text(path) -> str:
    return "\n".join(p.extract_text() for p in PdfReader(str(path)).pages)


def _flat(s: str) -> str:
    return re.sub(r"\s+", " ", s.replace("\xa0", " "))


def three_items():
    return [
        KPItem("KL4863RAQFS", "Kaspersky Endpoint Security для бизнеса – Стандартный", 50, D("1234.565"), None),
        KPItem("ID Store 487944", "Astra Linux Special Edition «Смоленск»", 1, D("0.125"), None),
        KPItem("RED-OS-WS-1Y", "РЕД ОС Рабочая станция, 1 год", 7, D("333.335"), None),
    ]


def test_format_money():
    assert format_money(D("1234567.891")) == "1 234 567,89"
    assert format_money(D("0")) == "0,00"
    assert format_money(D("5")) == "5,00"
    assert format_money(D("999.995")) == "1 000,00"
    assert format_money(D("-12.5")) == "-12,50"


def test_sums_and_half_up_rounding(tmp_path):
    res = build_kp(three_items(), client_name="ООО «Ромашка»", payment_terms=None,
                   delivery_term=None, valid_until=None, out_dir=str(tmp_path))
    assert isinstance(res, KPResult)
    sums = [ln.sum for ln in res.lines]
    # The unit price is rounded half-up to kopecks first, so price × qty = sum on paper:
    # 1234.565 → 1234.57 × 50 = 61728.50; 0.125 → 0.13 (banker's rounding gives 0.12);
    # 333.335 → 333.34 × 7 = 2333.38
    assert [ln.unit_price for ln in res.lines] == [D("1234.57"), D("0.13"), D("333.34")]
    assert sums == [D("61728.50"), D("0.13"), D("2333.38")]
    assert res.total == D("64062.01")
    assert res.total == sum(sums)
    assert all(s.as_tuple().exponent == -2 for s in sums)


def test_pdf_text_holds_everything(tmp_path):
    items = three_items()
    res = build_kp(items, client_name="ООО «Ромашка»", payment_terms="Предоплата 100 %",
                   delivery_term="5 рабочих дней", valid_until=date(2026, 12, 10),
                   out_dir=str(tmp_path), issue_date=date(2026, 11, 26))
    assert res.path.endswith(".pdf") and res.kp_id in res.path
    t = _flat(_text(res.path))
    for it in items:
        assert it.article in t
        assert _flat(it.name) in t
    for q in ("50", "7"):
        assert re.search(rf"(^|\s){q}(\s|$)", t)
    for s in ("61 728,50", "0,13", "2 333,38", "64 062,01", "1 234,57", "333,34"):
        assert s in t, s
    assert "ЧЕРНОВИК" in t
    assert "Куда: ООО «Ромашка»" in t
    assert "Исх. № бн от 26.11.2026." in t
    assert "Уважаемый заказчик!" in t
    assert "ПАО «Софтлайн» предлагает Вашему вниманию коммерческое предложение" in t
    assert "Условия оплаты: Предоплата 100 %." in t
    assert "Срок поставки: 5 рабочих дней." in t
    assert "Срок действия коммерческого предложения - до 10.12.2026." in t
    assert "Бондаренко Александр" in t and "Директор департамента" in t
    assert "119021, город Москва, ул Льва Толстого, д. 5 стр. 1" in t
    for h in ("Артикул", "Наименование", "Кол-во", "Цена, руб.", "Сумма, руб.", "В т.ч. НДС, руб."):
        assert h in t, h
    assert "Итого" in t


def test_missing_values_say_manager(tmp_path):
    res = build_kp(three_items(), client_name=None, payment_terms=None, delivery_term=None,
                   valid_until=None, out_dir=str(tmp_path))
    t = _flat(_text(res.path))
    assert "Условия оплаты: уточнит менеджер." in t
    assert "Срок поставки: уточнит менеджер." in t
    assert "Срок действия коммерческого предложения - до уточнит менеджер." in t
    assert "Куда: уточнит менеджер" in t
    # VAT cells: 3 lines + total
    assert t.count("уточнит менеджер") >= 3 + 4


def test_vat_given(tmp_path):
    items = [
        KPItem("A1", "Товар 1", 2, D("1200.00"), D("400.00")),
        KPItem("A2", "Товар 2", 1, D("600.00"), D("100.00")),
    ]
    res = build_kp(items, client_name="Х", payment_terms=None, delivery_term=None,
                   valid_until=None, out_dir=str(tmp_path))
    t = _flat(_text(res.path))
    assert "400,00" in t and "100,00" in t and "500,00" in t
    assert res.total == D("3000.00")


def test_twelve_items_fit_or_flow(tmp_path):
    items = [KPItem(f"ART-{i:03d}", f"Позиция номер {i}", i, D("100.10") * i, None) for i in range(1, 13)]
    res = build_kp(items, client_name="Х", payment_terms=None, delivery_term=None,
                   valid_until=None, out_dir=str(tmp_path))
    reader = PdfReader(res.path)
    t = _flat(_text(res.path))
    for it in items:
        assert it.article in t
    assert "Итого" in t and "Бондаренко Александр" in t
    assert len(reader.pages) in (1, 2)
    assert res.total == sum((D("100.10") * i * i).quantize(D("0.01")) for i in range(1, 13))


def test_long_list_flows_to_next_page_with_header(tmp_path):
    items = [KPItem(f"ART-{i:03d}", f"Позиция с длинным названием номер {i} " * 2, 1, D("10"), None)
             for i in range(1, 41)]
    res = build_kp(items, client_name="Х", payment_terms=None, delivery_term=None,
                   valid_until=None, out_dir=str(tmp_path))
    pages = PdfReader(res.path).pages
    assert len(pages) >= 2
    assert "Артикул" in pages[1].extract_text()  # header row repeats
    all_text = _flat(_text(res.path))
    assert "ART-001" in all_text and "ART-040" in all_text
    assert "ЧЕРНОВИК" in pages[1].extract_text()


def test_long_name_wraps(tmp_path):
    name = ("Лицензия на право использования программного обеспечения для защиты рабочих станций "
            "и файловых серверов с централизованным управлением, расширенной технической поддержкой "
            "на один год и правом обновления до новых версий в течение срока действия лицензии ОК")
    assert len(name) >= 250
    res = build_kp([KPItem("LONG-1", name, 3, D("999.99"), None)], client_name="Х",
                   payment_terms=None, delivery_term=None, valid_until=None, out_dir=str(tmp_path))
    raw = _text(res.path)
    lines = raw.splitlines()
    assert not any(name in ln for ln in lines)  # it is broken over several lines
    assert _flat(name) in _flat(raw)
    assert "2 999,97" in _flat(raw)


@pytest.mark.parametrize(
    "bad",
    [
        [],
        [KPItem("A", "B", 0, D("1"), None)],
        [KPItem("A", "B", 1, D("-1"), None)],
    ],
)
def test_bad_input(bad, tmp_path):
    with pytest.raises(ValueError):
        build_kp(bad, client_name=None, payment_terms=None, delivery_term=None,
                 valid_until=None, out_dir=str(tmp_path))
