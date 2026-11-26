"""КП with many rows: every row prints, the header repeats on each page, the total is on the last page with the last
row, the terms and the signer stay together, the footer says «Стр. N из M»."""
import re
from pathlib import Path
from datetime import date
from decimal import Decimal

import pytest
from pypdf import PdfReader

from app.kp.kp import KPItem, build_kp, format_money


def _items(n):
    return [KPItem(f"ART-{i:04d}-X{i % 7}", f"Позиция спецификации номер {i}, лицензия на 1 год", (i % 5) + 1,
                   Decimal("1000.10") + i) for i in range(1, n + 1)]


def _pages(path):
    return [re.sub(r"[ \xa0]+", " ", p.extract_text()) for p in PdfReader(str(path)).pages]


@pytest.mark.parametrize("n", [1, 3, 12, 30])
def test_every_row_and_the_total_print(tmp_path, n):
    items = _items(n)
    res = build_kp(items, client_name=None, payment_terms="100% предоплата", delivery_term="электронная поставка",
                   valid_until=date(2026, 12, 2), out_dir=str(tmp_path), issue_date=date(2026, 11, 27))
    want = sum((Decimal(str(it.unit_price)).quantize(Decimal("0.01")) * it.quantity for it in items), Decimal(0))
    assert res.total == want and len(res.lines) == n
    pages = _pages(res.path)
    text = "\n".join(pages)
    for it in items:
        assert it.article in text, it.article
    assert format_money(want) in pages[-1]  # the total is on the last page
    assert "Итого" in pages[-1] and "Бондаренко Александр" in pages[-1]
    for i, p in enumerate(pages, 1):
        assert "Артикул" in p and "Наименование" in p  # the header row repeats
        assert f"Стр. {i} из {len(pages)}" in p
    if n == 30:
        assert len(pages) >= 2
        # the last item row is on the page of the total (the total never stands alone at the top of a page)
        assert items[-1].article in pages[-1]


# ---------------------------------------------------------------- likeness to the customer's template

ASSETS = Path(__file__).resolve().parent.parent / "app" / "kp" / "assets"


def _build1(tmp_path, **kw):
    return build_kp(_items(1), client_name=None, payment_terms="100% предоплата", delivery_term=None,
                    valid_until=date(2026, 12, 2), out_dir=str(tmp_path), issue_date=date(2026, 11, 27), **kw)


def test_no_asset_is_the_stamp_and_signature():
    """The template's stamp with a signature (346 × 287) must never be in the product."""
    from PIL import Image
    sizes = {f.name: Image.open(f).size for f in ASSETS.rglob("*.png")}
    assert sizes == {"softline_logo.png": (381, 75), "footer_slogan.png": (1049, 128)}
    assert (346, 287) not in sizes.values()


def test_pdf_holds_the_logo_and_the_slogan_only(tmp_path):
    r = PdfReader(_build1(tmp_path).path)
    imgs = [(i.image.size) for i in r.pages[0].images]
    assert sorted(imgs) == sorted([(381, 75), (1049, 128)])


def test_fonts_are_the_open_ones(tmp_path):
    r = PdfReader(_build1(tmp_path).path)
    names = set()
    for page in r.pages:
        for f in (page["/Resources"].get("/Font") or {}).values():
            names.add(str(f.get_object()["/BaseFont"]))
    assert any("OpenSans-Regular" in n for n in names) and any("OpenSans-Light" in n for n in names)
    assert not any("DejaVu" in n or "Tahoma" in n or "Segoe" in n for n in names)


def test_draft_and_approved_marks(tmp_path):
    draft = " ".join(" ".join(_pages(_build1(tmp_path).path)).split())
    assert "ЧЕРНОВИК · ПРОВЕРЯЕТ МЕНЕДЖЕР" in draft and "Подпись и печать — после проверки менеджером" in draft
    ok = " ".join(" ".join(_pages(_build1(tmp_path, approved=True).path)).split())
    assert "ЧЕРНОВИК" not in ok and "Подпись и печать ставит менеджер" in ok
    assert "Цена указана с учетом всех налогов, сборов, и других обязательных платежей." in ok


def test_letterhead_only_on_page_one_slogan_on_every_page(tmp_path):
    items = _items(30)
    res = build_kp(items, client_name=None, payment_terms=None, delivery_term=None, valid_until=None,
                   out_dir=str(tmp_path), issue_date=date(2026, 11, 27))
    r = PdfReader(res.path)
    assert len(r.pages) >= 2
    for i, page in enumerate(r.pages):
        sizes = [im.image.size for im in page.images]
        assert (1049, 128) in sizes
        assert ((381, 75) in sizes) == (i == 0)
        assert ("119021, город Москва" in page.extract_text()) == (i == 0)
