"""Draft commercial offer (КП) as an A4 PDF that follows data/kp_template.pdf.

All money is Decimal. The unit price is rounded half-up to kopecks first, then
line sum = unit price × quantity, total = sum of line sums. The model never
computes a number here. Every page carries the mark «ЧЕРНОВИК · проверяет менеджер».
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from app.kp.requisites import customer_line

FONT_DIR = Path(__file__).with_name("fonts")
FONT = "DejaVuSans"
FONT_BOLD = "DejaVuSans-Bold"
KOP = Decimal("0.01")
MANAGER = "уточнит менеджер"
DRAFT_MARK = "ЧЕРНОВИК · проверяет менеджер"

# Text of the template (data/kp_template.pdf).
ADDRESS_LINES = [
    "119021, город Москва, ул Льва Толстого, д. 5 стр. 1, этаж 3, помещ. 1, ком. №2, 2а (а-311)",
    "Т +7 495 232 00 23 | info@softline.com",
    "www.softline.ru | www.softline.com",
]
OFFER_SENTENCE = "ПАО «Софтлайн» предлагает Вашему вниманию коммерческое предложение на следующих условиях:"
TAX_SENTENCE = "Цена указана с учетом всех налогов, сборов, и других обязательных платежей."
# The draft does not know the VAT of a feed price: say where the price comes from instead.
PRICE_SOURCE_SENTENCE = "Цены из каталога Store на {date}. НДС уточнит менеджер."
SIGNER = ["Бондаренко Александр", "Директор департамента"]
# Table geometry (mm). The article column fits the longest article of the document on one line;
# «Наименование» takes the rest. Fixed columns: Кол-во, Цена, Сумма, НДС.
TABLE_W = 180.0
FIXED_COLS = [16.0, 25.0, 26.0, 26.0]
ART_MIN_MM, ART_MAX_MM = 20.0, 46.0
ART_FONT, ART_FONT_MIN = 8.5, 6.0
CELL_PAD = 3  # points, left and right

HEADERS = ["Артикул", "Наименование", "Кол-во", "Цена, руб.", "Сумма, руб.", "В т.ч. НДС, руб."]


@dataclass
class KPItem:
    """One position. vat_amount = VAT included in the line sum, or None if unknown."""

    article: str
    name: str
    quantity: int
    unit_price: Decimal
    vat_amount: Decimal | None = None
    note: str | None = None  # what one шт. means, for example «пакет на 50 ПК»


@dataclass
class KPLine:
    article: str
    name: str
    quantity: int
    unit_price: Decimal
    sum: Decimal
    vat_amount: Decimal | None
    note: str | None = None


@dataclass
class KPResult:
    path: str
    kp_id: str
    total: Decimal
    lines: list[KPLine]
    vat_total: Decimal | None = None


def money(value: Decimal) -> Decimal:
    """Round half-up to kopecks."""
    return Decimal(value).quantize(KOP, rounding=ROUND_HALF_UP)


def format_money(value: Decimal) -> str:
    """Format as «1 234 567,89»."""
    v = money(value)
    sign = "-" if v < 0 else ""
    whole, frac = f"{abs(v):.2f}".split(".")
    groups = []
    while whole:
        groups.insert(0, whole[-3:])
        whole = whole[:-3]
    return f"{sign}{' '.join(groups)},{frac}"


def _register_fonts() -> None:
    if FONT not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(FONT, str(FONT_DIR / "DejaVuSans.ttf")))
        pdfmetrics.registerFont(TTFont(FONT_BOLD, str(FONT_DIR / "DejaVuSans-Bold.ttf")))


def coupon_price(unit: Decimal, pct: Decimal) -> Decimal:
    """Unit price after the coupon, half-up to kopecks. Same rule as policy.apply_coupon (the chat card)."""
    unit = money(Decimal(unit))
    return money(unit - money(unit * Decimal(pct) / 100))


def discount_rows(total: Decimal, discount: dict | None,
                  lines: list[KPLine] | None = None) -> tuple[Decimal, Decimal] | None:
    """(discount amount, total after it) for the 5 % coupon of the dialog; None with no coupon.

    With `lines`: each unit price after the coupon is rounded to kopecks first, the row total = that unit ×
    quantity, and the total after = the sum of these rows (so the card and the paper agree).
    With no lines: amount = total × percent / 100, total after = total − amount. Decimal, half-up."""
    if not discount:
        return None
    pct = Decimal(str(discount.get("percent") or 0))
    if pct <= 0 or pct > 5:
        raise ValueError(f"discount {pct} %: the agent may give 5 % at most")
    if lines:
        after = sum((coupon_price(ln.unit_price, pct) * ln.quantity for ln in lines), Decimal("0.00"))
        return money(total - after), money(after)
    amount = money(total * pct / 100)
    return amount, money(total - amount)


def compute_lines(items: list[KPItem]) -> tuple[list[KPLine], Decimal, Decimal | None]:
    """Check the items and compute line sums, the total and the VAT total (None if any VAT is unknown)."""
    if not items:
        raise ValueError("КП без позиций")
    lines: list[KPLine] = []
    for it in items:
        if not isinstance(it.quantity, int) or isinstance(it.quantity, bool) or it.quantity <= 0:
            raise ValueError(f"bad quantity for {it.article!r}: {it.quantity!r}")
        price = Decimal(it.unit_price)
        if price < 0:
            raise ValueError(f"negative price for {it.article!r}")
        unit = money(price)
        vat = None if it.vat_amount is None else money(Decimal(it.vat_amount))
        note = (getattr(it, "note", None) or "").strip() or None
        lines.append(KPLine(it.article, it.name, it.quantity, unit, money(unit * it.quantity), vat, note))
    total = sum((ln.sum for ln in lines), Decimal("0.00"))
    vat_total = None
    if all(ln.vat_amount is not None for ln in lines):
        vat_total = sum((ln.vat_amount for ln in lines), Decimal("0.00"))
    return lines, total, vat_total


def _p(text: str, style: ParagraphStyle) -> Paragraph:
    return Paragraph(escape(text), style)


def _customer_par(customer: dict, style: ParagraphStyle) -> Paragraph:
    """«Заказчик: <company>,» on the first line, «ИНН …, КПП …» on the second (no break inside a number)."""
    line = customer_line(customer)
    head, _, tail = line.partition(", ИНН ")
    return Paragraph(f"{escape(head)},<br/>ИНН {escape(tail)}", style)


def article_column(articles: list[str]) -> tuple[float, float]:
    """Width (points) and font size for the article column so that no article wraps.

    The width fits the longest article at ART_FONT, within ART_MIN_MM..ART_MAX_MM. When the longest
    article is wider than the maximum, the font shrinks (down to ART_FONT_MIN) to keep it on one line.
    """
    _register_fonts()
    widest = max((pdfmetrics.stringWidth(a, FONT, ART_FONT) for a in articles), default=0.0)
    head = pdfmetrics.stringWidth(HEADERS[0], FONT_BOLD, ART_FONT)
    need = max(widest, head) + 2 * CELL_PAD + 1
    width = min(max(need, ART_MIN_MM * mm), ART_MAX_MM * mm)
    size = ART_FONT
    if need > width:
        size = max(ART_FONT_MIN, ART_FONT * (width - 2 * CELL_PAD - 1) / widest)
    return width, size


def build_kp(
    items: list[KPItem],
    *,
    client_name: str | None,
    payment_terms: str | None,
    delivery_term: str | None,
    valid_until: date | None,
    out_dir: str = "var/kp",
    issue_date: date | None = None,
    price_date: date | None = None,
    discount: dict | None = None,
    customer: dict | None = None,
) -> KPResult:
    """Write the draft КП PDF and return its path, id, total and computed lines.

    price_date = date of the feed the prices come from (default: the document date). It is printed
    in place of the tax sentence when any VAT cell is unknown.
    customer = {company, inn, kpp} checked by app/kp/requisites.validate: the row «Заказчик: …, ИНН …, КПП …»
    takes the place of «Куда: [Наименование заказчика]» of the template.
    """
    lines, total, vat_total = compute_lines(items)
    disc = discount_rows(total, discount, lines)
    _register_fonts()
    issue = issue_date or date.today()
    kp_id = f"KP-{issue:%Y%m%d}-{uuid.uuid4().hex[:6]}"
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{kp_id}.pdf"

    base = ParagraphStyle("base", fontName=FONT, fontSize=9, leading=11.5)
    small = ParagraphStyle("small", parent=base, fontSize=8.5, leading=10.5, textColor=colors.HexColor("#555555"))
    right = ParagraphStyle("right", parent=base, alignment=TA_RIGHT)
    center = ParagraphStyle("center", parent=base, alignment=TA_CENTER)
    cell = ParagraphStyle("cell", parent=base, fontSize=8.5, leading=10.5)
    note_style = ParagraphStyle("note", parent=cell, fontSize=7.5, leading=9.5, textColor=colors.HexColor("#555555"))
    cell_c = ParagraphStyle("cellc", parent=cell, alignment=TA_CENTER)
    cell_r = ParagraphStyle("cellr", parent=cell, alignment=TA_RIGHT)
    head = ParagraphStyle("head", parent=cell, fontName=FONT_BOLD, alignment=TA_CENTER)
    bold_c = ParagraphStyle("boldc", parent=cell, fontName=FONT_BOLD, alignment=TA_CENTER)
    bold_r = ParagraphStyle("boldr", parent=cell, fontName=FONT_BOLD, alignment=TA_RIGHT)
    mark = ParagraphStyle("mark", parent=base, fontName=FONT_BOLD, fontSize=11, leading=14,
                          textColor=colors.HexColor("#C62828"), alignment=TA_CENTER)
    company = ParagraphStyle("company", parent=base, fontName=FONT_BOLD, fontSize=13, leading=16,
                             textColor=colors.HexColor("#B0182A"))

    story = []
    # Header: address block on the left, «Куда» and «Исх.» on the right.
    left = [_p("ПАО «Софтлайн»", company)] + [_p(t, small) for t in ADDRESS_LINES]
    right_col = [
        Spacer(1, 6),
        _customer_par(customer, right) if customer else _p(f"Куда: {client_name or MANAGER}", right),
        Spacer(1, 6),
        _p(f"Исх. № бн от {issue:%d.%m.%Y}.", right),
    ]
    header = Table([[left, right_col]], colWidths=[95 * mm, 85 * mm])
    header.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"),
                                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                                ("RIGHTPADDING", (0, 0), (-1, -1), 0)]))
    story += [header, Spacer(1, 8 * mm), _p(DRAFT_MARK, mark), Spacer(1, 5 * mm),
              _p("Уважаемый заказчик!", center), Spacer(1, 3 * mm),
              _p(OFFER_SENTENCE, center), Spacer(1, 4 * mm)]

    art_w, art_size = article_column([ln.article for ln in lines])
    name_w = TABLE_W * mm - art_w - sum(FIXED_COLS) * mm
    rows = [[_p(h, head) for h in HEADERS]]
    for ln in lines:
        # A plain string cell never wraps, so the article stays one token for a reader and for text extraction.
        name_cell = [_p(ln.name, cell)]
        if ln.note:
            # the agent tool may send the note already as «1 шт. (пакет на 50 ПК)»: do not wrap it twice
            note = ln.note if ln.note.startswith(f"{ln.quantity} шт.") else f"{ln.quantity} шт. ({ln.note})"
            name_cell.append(_p(note, note_style))
        rows.append([
            ln.article,
            name_cell,
            _p(str(ln.quantity), cell_c),
            _p(format_money(ln.unit_price), cell_r),
            _p(format_money(ln.sum), cell_r),
            _p(format_money(ln.vat_amount) if ln.vat_amount is not None else MANAGER, cell_r),
        ])
    rows.append([
        "", _p("Итого", bold_c), "", "",
        _p(format_money(total), bold_r),
        _p(format_money(vat_total) if vat_total is not None else MANAGER, bold_r),
    ])
    if disc:
        pct = Decimal(str(discount["percent"])).normalize()
        code = f" {discount['code']}" if discount.get("code") else ""
        rows.append(["", _p(f"Скидка {pct} % по купону{code}", cell), "", "",
                     _p("-" + format_money(disc[0]), cell_r), _p(MANAGER, cell_r)])
        rows.append(["", _p("Итого со скидкой", bold_c), "", "", _p(format_money(disc[1]), bold_r), ""])
    table = Table(rows, colWidths=[art_w, name_w] + [w * mm for w in FIXED_COLS], repeatRows=1)
    table.setStyle(TableStyle([
        ("FONTNAME", (0, 1), (0, -1), FONT),
        ("FONTSIZE", (0, 1), (0, -1), art_size),
        ("GRID", (0, 0), (-1, -1), 0.6, colors.black),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LEFTPADDING", (0, 0), (-1, -1), 3),
        ("RIGHTPADDING", (0, 0), (-1, -1), 3),
    ]))
    story += [table, Spacer(1, 5 * mm)]

    tax_line = TAX_SENTENCE if vat_total is not None else \
        PRICE_SOURCE_SENTENCE.format(date=f"{(price_date or issue):%d.%m.%Y}")
    terms = [
        tax_line,
        f"Условия оплаты: {payment_terms or MANAGER}.",
        f"Срок поставки: {delivery_term or MANAGER}.",
        f"Срок действия коммерческого предложения - до "
        f"{valid_until.strftime('%d.%m.%Y') if valid_until else MANAGER}.",
    ]
    story += [_p(t, base) for t in terms]
    story += [Spacer(1, 18 * mm), _p(SIGNER[0], base), _p(SIGNER[1], base)]

    def on_page(canv, doc):
        canv.saveState()
        canv.setFont(FONT_BOLD, 54)
        canv.setFillColor(colors.Color(0.8, 0.1, 0.1, alpha=0.10))
        canv.translate(A4[0] / 2, A4[1] / 2)
        canv.rotate(45)
        canv.drawCentredString(0, 0, "ЧЕРНОВИК")
        canv.restoreState()
        canv.saveState()
        canv.setFont(FONT, 7.5)
        canv.setFillColor(colors.HexColor("#777777"))
        canv.drawString(15 * mm, 10 * mm, f"{DRAFT_MARK} · {kp_id}")
        canv.drawRightString(A4[0] - 15 * mm, 10 * mm, f"Стр. {doc.page}")
        canv.restoreState()

    doc = SimpleDocTemplate(str(path), pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm,
                            topMargin=15 * mm, bottomMargin=18 * mm,
                            title=f"Коммерческое предложение (черновик) {kp_id}", author="ПАО «Софтлайн»")
    doc.build(story, onFirstPage=on_page, onLaterPages=on_page)
    total = disc[1] if disc else total
    return KPResult(path=str(path), kp_id=kp_id, total=total, lines=lines, vat_total=vat_total)
