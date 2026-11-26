"""КП layout: articles never wrap, the quantity note prints, the tax line says only what the draft knows."""
import re
from datetime import date
from decimal import Decimal

from pypdf import PdfReader

from app.kp.kp import KPItem, build_kp

D = Decimal


def _text(path) -> str:
    return "\n".join(p.extract_text() for p in PdfReader(str(path)).pages)


def _flat(s: str) -> str:
    return re.sub(r"\s+", " ", s.replace("\xa0", " "))


def _build(items, tmp_path, **kw):
    args = dict(client_name="ООО «Пример»", payment_terms=None, delivery_term=None, valid_until=None,
                out_dir=str(tmp_path), issue_date=date(2026, 11, 26))
    args.update(kw)
    return build_kp(items, **args)


def test_long_article_is_one_token(tmp_path):
    items = [
        KPItem("LBW-BC-12M-50-A3", "Lightning Backup Workstation, базовая лицензия на 12 месяцев", 1, D("27153.00")),
        KPItem("KL4863RAQFS", "Kaspersky Endpoint Security для бизнеса Стандартный", 50, D("2715.30")),
    ]
    res = _build(items, tmp_path)
    lines = [ln.strip() for ln in _text(res.path).splitlines()]
    for it in items:
        assert it.article in lines, (it.article, lines)


def test_twenty_char_article_fits(tmp_path):
    art = "ABCD-EFGH-12M-50-XYZ"
    assert len(art) == 20
    res = _build([KPItem(art, "Позиция с артикулом из двадцати знаков", 2, D("100.00"))], tmp_path)
    lines = [ln.strip() for ln in _text(res.path).splitlines()]
    assert art in lines


def test_article_with_space_is_not_split(tmp_path):
    res = _build([KPItem("ID Store 487944", "Astra Linux", 1, D("10.00"))], tmp_path)
    assert "ID Store 487944" in [ln.strip() for ln in _text(res.path).splitlines()]


def test_note_prints(tmp_path):
    res = _build([KPItem("KL4313RAQFS", "Kaspersky Security для почтовых серверов", 1, D("83547.00"),
                         note="пакет на 50 ПК")], tmp_path)
    t = _flat(_text(res.path))
    assert "1 шт. (пакет на 50 ПК)" in t


def test_old_callers_work_without_note(tmp_path):
    res = _build([KPItem("A1", "Товар", 3, D("5.00"), None)], tmp_path)
    assert res.total == D("15.00")
    assert "шт. (" not in _flat(_text(res.path))


def test_tax_line_when_vat_unknown(tmp_path):
    res = _build([KPItem("A1", "Товар", 1, D("5.00"))], tmp_path, price_date=date(2026, 11, 25))
    t = _flat(_text(res.path))
    assert "Цены из каталога Store на 25.11.2026. НДС уточнит менеджер." in t
    # 2026-11-27: the template's own first line stays verbatim; the catalog note is a small line under the four lines
    assert "Цена указана с учетом всех налогов, сборов, и других обязательных платежей." in t


def test_tax_line_defaults_to_issue_date(tmp_path):
    t = _flat(_text(_build([KPItem("A1", "Товар", 1, D("5.00"))], tmp_path).path))
    assert "Цены из каталога Store на 26.11.2026. НДС уточнит менеджер." in t


def test_tax_line_when_vat_known(tmp_path):
    res = _build([KPItem("A1", "Товар", 1, D("120.00"), D("20.00"))], tmp_path)
    t = _flat(_text(res.path))
    assert "Цена указана с учетом всех налогов" in t
    assert "НДС уточнит менеджер" not in t


def test_very_long_article_shrinks_font_not_wraps(tmp_path):
    from app.kp.kp import ART_FONT, ART_MAX_MM, article_column
    from reportlab.lib.units import mm
    art = "VERYLONG-ARTICLE-CODE-1234567890-XYZ"
    width, size = article_column([art])
    assert width <= ART_MAX_MM * mm + 0.01
    assert size < ART_FONT
    res = _build([KPItem(art, "Позиция", 1, D("1.00"))], tmp_path)
    assert art in [ln.strip() for ln in _text(res.path).splitlines()]


def test_short_articles_give_width_to_name(tmp_path):
    from app.kp.kp import ART_MIN_MM, article_column
    from reportlab.lib.units import mm
    width, _ = article_column(["A1", "B2"])
    assert width == ART_MIN_MM * mm
