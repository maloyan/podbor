"""Commercial offer (КП) as an A4 PDF that reproduces data/kp_template.pdf (ПАО «Софтлайн»).

Layout measured on the template (points from the top left of A4 595.3 × 841.9): the logo at 50/41.9, the address
block in a light sans at 48.6 with baselines 94.2 … 138.1, «Куда» and «Исх.» right-aligned at 560, «Уважаемый
заказчик!» centered at 209.4, the table 35.5 … 567 from 247.3 (columns 63 / 206 / 35 / 71 / 71 / 85), the four terms
lines at 78.6 with 12.5 pt leading, the signer at 61.7, the stamp place 355.8/490.1 (166.5 × 138), the slogan image
at 108.7/775.6 on every page. The stamp and signature of the template are NEVER reproduced: a dashed box marks their
place. A draft (approved=False) carries one crimson line «ЧЕРНОВИК · проверяет менеджер» and the footer line.

Fonts: Tahoma and Segoe UI of the template are proprietary; Open Sans (SIL OFL, app/kp/assets/fonts) replaces them,
sized to the template's line widths; DejaVu is the fallback when a file is missing.

All money is Decimal. The unit price is rounded half-up to kopecks first, then line sum = unit price × quantity,
total = sum of line sums. The model never computes a number here.
"""
from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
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
from reportlab.pdfgen import canvas as rl_canvas
from reportlab.platypus import BaseDocTemplate, Flowable, Frame, PageTemplate, Paragraph, Spacer, Table, TableStyle

from app.kp.requisites import customer_line

FONT_DIR = Path(__file__).with_name("fonts")
ASSETS = Path(__file__).with_name("assets")
LOGO_PNG = ASSETS / "softline_logo.png"
SLOGAN_PNG = ASSETS / "footer_slogan.png"
# (name, file) of the open fonts; DejaVu when a file is missing
FONT_FILES = {"KP-Regular": "OpenSans-Regular.ttf", "KP-Bold": "OpenSans-Bold.ttf", "KP-Light": "OpenSans-Light.ttf"}
FONT, FONT_BOLD, FONT_LIGHT = "KP-Regular", "KP-Bold", "KP-Light"
KOP = Decimal("0.01")
MANAGER = "уточнит менеджер"
DRAFT_MARK = "ЧЕРНОВИК · проверяет менеджер"
SIGN_DRAFT = "Подпись и печать — после проверки менеджером"
SIGN_APPROVED = "Подпись и печать ставит менеджер"
CRIMSON = colors.HexColor("#A50F2D")
GRAY = colors.HexColor("#595959")
LIGHT_GRAY = colors.HexColor("#8C8C8C")

# Text of the template (data/kp_template.pdf), line breaks as in the template.
ADDRESS_LINES = [
    "119021, город Москва, ул Льва Толстого, д.",
    "5 стр. 1, этаж 3, помещ. 1, ком. №2, 2а (а-311)",
    "Т +7 495 232 00 23 | info@softline.com",
    "www.softline.ru | www.softline.com",
]
OFFER_SENTENCE = "ПАО «Софтлайн» предлагает Вашему вниманию коммерческое предложение на следующих условиях:"
TAX_SENTENCE = "Цена указана с учетом всех налогов, сборов, и других обязательных платежей."
# The draft does not know the VAT of a feed price: a small gray note under the four template lines says where the
# price comes from.
PRICE_SOURCE_SENTENCE = "Цены из каталога Store на {date}. НДС уточнит менеджер."
# Every row has the VAT of its product card (app/pages/vat.py: hasVat, vatPercents): the note names it instead.
PRICE_VAT_SENTENCE = "Цены из каталога Store на {date}. НДС по данным карточек товаров: {vat}."
NO_VAT = "без НДС"
SIGNER = ["Бондаренко Александр", "Директор департамента"]
# Table geometry of the template (points): Артикул 63, Наименование 206.25, Кол-во 35.35, Цена 70.8, Сумма 71,
# НДС 85.1. The article column grows to fit the longest article on one line; «Наименование» gives the room.
TABLE_X, TABLE_W = 35.5, 531.5
COLS = [63.0, 206.25, 35.35, 70.8, 71.0, 85.1]
ART_MIN_MM, ART_MAX_MM = 63.0 / mm, 46.0
# sizes: Open Sans at these sizes has the line widths of Tahoma 9 / 9.96 and Segoe UI Light 11.04 of the template
BODY, BIG, ADDR = 8.6, 9.5, 10.0
ART_FONT, ART_FONT_MIN = 8.0, 6.0
CELL_PAD = 3  # points, left and right

HEADERS = ["Артикул", "Наименование", "Кол-во", "Цена, руб.", "Сумма, руб.", "В т.ч. НДС,<br/>руб."]

MSK = timezone(timedelta(hours=3))  # Europe/Moscow, UTC+3 all year since 2014 (no tz database needed)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def today_msk() -> date:
    """Today in Moscow: every date of the КП and of the answers (the shop works in Moscow time)."""
    return _utcnow().astimezone(MSK).date()


@dataclass
class KPItem:
    """One position. vat_amount = VAT included in the line sum, or None if unknown."""

    article: str
    name: str
    quantity: int
    unit_price: Decimal
    vat_amount: Decimal | None = None
    note: str | None = None  # what one шт. means, for example «пакет на 50 ПК»
    card_vat: tuple[bool, int] | None = None  # (hasVat, vatPercents) of the product card; None = unknown


@dataclass
class KPLine:
    article: str
    name: str
    quantity: int
    unit_price: Decimal
    sum: Decimal
    vat_amount: Decimal | None
    note: str | None = None
    vat_free: bool = False  # the product card says the price holds no VAT: the cell shows «без НДС»
    vat_rate: int | None = None  # the card's VAT rate when vat_amount comes from the card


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
    """Open Sans from app/kp/assets/fonts under the names KP-*; DejaVu under the same names when a file is missing."""
    if FONT in pdfmetrics.getRegisteredFontNames():
        return
    fallback = {"KP-Regular": "DejaVuSans.ttf", "KP-Bold": "DejaVuSans-Bold.ttf", "KP-Light": "DejaVuSans.ttf"}
    for name, fn in FONT_FILES.items():
        path = ASSETS / "fonts" / fn
        pdfmetrics.registerFont(TTFont(name, str(path if path.exists() else FONT_DIR / fallback[name])))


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
        line_sum = money(unit * it.quantity)
        free, rate = False, None
        card = getattr(it, "card_vat", None)
        if vat is None and card is not None:
            if card[0]:  # the price holds VAT at the card's rate: VAT = sum × p / (100 + p), half-up to kopecks
                rate = int(card[1])
                vat = money(line_sum * rate / (100 + rate))
            else:
                free, vat = True, Decimal("0.00")
        lines.append(KPLine(it.article, it.name, it.quantity, unit, line_sum, vat, note, free, rate))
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


PAGE_W, PAGE_H = A4


def _top(y: float) -> float:
    """A y measured from the top of the template page, in reportlab coordinates."""
    return PAGE_H - y


class SignBlock(Flowable):
    """The signer at the left (as the template) and, in place of the template's stamp and signature, a light dashed
    box with a small gray note. The real stamp and signature are never drawn."""

    def __init__(self, width: float, approved: bool):
        super().__init__()
        self.width, self.height, self.approved = width, 138.0, approved

    def wrap(self, aw, ah):
        return self.width, self.height

    def draw(self):
        c = self.canv
        c.saveState()
        c.setFont(FONT, 9.0)
        c.setFillColor(colors.black)
        c.drawString(26.2, self.height - 63.8, SIGNER[0])
        c.drawString(26.2, self.height - 77.8, SIGNER[1])
        x, w = 320.3, 166.5
        c.setStrokeColor(colors.HexColor("#BDBDBD"))
        c.setLineWidth(0.6)
        c.setDash(3, 2)
        c.roundRect(x, 0, w, self.height, 6, stroke=1, fill=0)
        c.setFillColor(LIGHT_GRAY)
        c.setFont(FONT, 7.5)
        text = SIGN_APPROVED if self.approved else SIGN_DRAFT
        words, lines, cur = text.split(), [], ""
        for wd in words:
            nxt = (cur + " " + wd).strip()
            if pdfmetrics.stringWidth(nxt, FONT, 7.5) > w - 24 and cur:
                lines.append(cur)
                cur = wd
            else:
                cur = nxt
        lines.append(cur)
        y0 = self.height / 2 + (len(lines) - 1) * 5
        for i, ln in enumerate(lines):
            c.drawCentredString(x + w / 2, y0 - i * 10, ln)
        c.restoreState()


def _canvas_class(kp_id: str, approved: bool):
    class _NumberedCanvas(rl_canvas.Canvas):
        """On every page: the slogan image of the template and the small gray footer line with the КП number and
        «Стр. N из M» (the pages are kept until the end, then each gets the total count)."""

        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            self._pages: list[dict] = []

        def showPage(self):
            self._pages.append(dict(self.__dict__))
            self._startPage()

        def save(self):
            total = len(self._pages)
            for st in self._pages:
                self.__dict__.update(st)
                self.saveState()
                if SLOGAN_PNG.exists():
                    self.drawImage(str(SLOGAN_PNG), 108.7, _top(821.9), 378.0, 46.3, mask="auto")
                self.setFont(FONT, 7.0)
                self.setFillColor(LIGHT_GRAY)
                left = f"{DRAFT_MARK} · {kp_id}" if not approved else f"Коммерческое предложение {kp_id}"
                self.drawString(TABLE_X, _top(766.0), left)
                self.drawRightString(TABLE_X + TABLE_W, _top(766.0), f"Стр. {self._pageNumber} из {total}")
                self.restoreState()
                super().showPage()
            super().save()
    return _NumberedCanvas


def _letterhead(c, customer: dict | None, client_name: str | None, issue: date, approved: bool) -> None:
    """Page 1 only: the logo, the address block, «Куда» / «Исх.», and the draft line."""
    c.saveState()
    if LOGO_PNG.exists():
        c.drawImage(str(LOGO_PNG), 50.0, _top(68.9), 137.5, 27.0, mask="auto")
    c.setFont(FONT_LIGHT, ADDR)
    c.setFillColor(GRAY)
    for y, line in zip((94.2, 108.9, 123.5, 138.1), ADDRESS_LINES):
        c.drawString(48.6, _top(y), line)
    c.setFillColor(colors.black)
    c.setFont(FONT, BIG)
    right = 560.1
    if customer:
        # the template's own label «Куда: [Наименование заказчика]» with the organizer's fields (2026-11-26: ИНН, КПП,
        # название компании «для графы Заказчик»): «Куда: <company>,» then «ИНН …, КПП …», right-aligned
        tail = customer_line(customer).partition(", ИНН ")[2]
        lines = _split(f"Куда: {customer['company']},", FONT, BIG, 250.0) + [f"ИНН {tail}"]
    else:
        lines = _split(f"Куда: {client_name or MANAGER}", FONT, BIG, 250.0)
    y = 66.7
    for ln in lines:
        c.drawRightString(right, _top(y), ln)
        y += 12.0
    c.drawRightString(right, _top(max(90.7, y + 2.0)), f"Исх. № бн от {issue:%d.%m.%Y}.")
    if not approved:
        c.setFillColor(CRIMSON)
        c.setFont(FONT_BOLD, 8.0)
        c.drawCentredString(TABLE_X + TABLE_W / 2, _top(178.0), DRAFT_MARK.upper())
    c.restoreState()


def _split(text: str, font: str, size: float, width: float) -> list[str]:
    from reportlab.lib.utils import simpleSplit  # noqa: PLC0415
    return simpleSplit(text, font, size, width) or [text]


PREPAY_RE = re.compile(r"^\s*100\s*%?\s*предоплат", re.IGNORECASE)


def payment_line(payment_terms: str | None) -> str:
    """The «Условия оплаты» line of the КП. Wave 14 (R05): «100% предоплата» has no source: the knowledge base
    (app/kb/entries.yaml, the Store delivery and payment pages) names no prepayment rule, and its entry on a
    deferral says the managers decide («Постоплата и отсрочка ... уточнит менеджер»). So that default text is never
    printed; any other terms text of the caller (a manager's own words) is."""
    terms = (payment_terms or "").strip()
    if not terms or PREPAY_RE.match(terms):
        terms = MANAGER
    return f"Условия оплаты: {terms}."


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
    approved: bool = False,
) -> KPResult:
    """Write the КП PDF by the template and return its path, id, total and computed lines.

    price_date = date of the feed the prices come from (default: the document date): a small gray note under the
    four template lines when any VAT cell is unknown.
    customer = {company, inn, kpp} checked by app/kp/requisites.validate: «Куда: <company>,» and «ИНН …, КПП …» on
    the next line; with no customer «Куда: <client_name or «уточнит менеджер»>».
    approved = the manager approved the КП: no draft line, «КП …» in the footer, the signature box says that the
    manager signs and stamps. The real stamp and signature are never drawn.
    """
    lines, total, vat_total = compute_lines(items)
    disc = discount_rows(total, discount, lines)
    if disc and any(ln.vat_rate is not None for ln in lines):
        # a coupon changes the sums: a card VAT amount before the discount is not the VAT of the paid price
        for ln in lines:
            if ln.vat_rate is not None:
                ln.vat_amount, ln.vat_rate = None, None
        vat_total = None
    all_free = vat_total is not None and all(ln.vat_free for ln in lines)
    card_vat_note = None
    if vat_total is not None and any(ln.vat_free or ln.vat_rate is not None for ln in lines):
        if all_free:
            card_vat_note = "не облагается"
        else:
            by_rate: dict[int, Decimal] = {}
            for ln in lines:
                if ln.vat_rate is not None:
                    by_rate[ln.vat_rate] = by_rate.get(ln.vat_rate, Decimal("0.00")) + ln.vat_amount
            parts = [f"в том числе НДС {r} %: {format_money(s)} руб." for r, s in sorted(by_rate.items())]
            if any(ln.vat_free for ln in lines):
                parts.append("остальные позиции без НДС")
            card_vat_note = "; ".join(parts).replace("руб.;", "руб.,").rstrip(".")
    _register_fonts()
    issue = issue_date or today_msk()
    kp_id = f"KP-{issue:%Y%m%d}-{uuid.uuid4().hex[:6]}"
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{kp_id}.pdf"

    big = ParagraphStyle("big", fontName=FONT, fontSize=BIG, leading=12, alignment=TA_CENTER)
    cell = ParagraphStyle("cell", fontName=FONT, fontSize=BODY, leading=10.5)
    note_style = ParagraphStyle("note", parent=cell, fontSize=7.2, leading=9, textColor=GRAY)
    cell_c = ParagraphStyle("cellc", parent=cell, alignment=TA_CENTER)
    cell_r = ParagraphStyle("cellr", parent=cell, alignment=TA_RIGHT)
    vat_style = ParagraphStyle("vat", parent=cell, fontSize=6.8, leading=8, alignment=TA_RIGHT, textColor=LIGHT_GRAY)
    head = ParagraphStyle("head", parent=cell, fontName=FONT_BOLD, alignment=TA_CENTER)
    bold_c = ParagraphStyle("boldc", parent=cell, fontName=FONT_BOLD, alignment=TA_CENTER)
    bold_r = ParagraphStyle("boldr", parent=cell, fontName=FONT_BOLD, alignment=TA_RIGHT)
    terms_style = ParagraphStyle("terms", fontName=FONT, fontSize=BODY, leading=12.5, leftIndent=43.1)
    src_style = ParagraphStyle("src", fontName=FONT, fontSize=7.2, leading=10, leftIndent=43.1, textColor=LIGHT_GRAY)

    def vat_cell(v: Decimal | None, free: bool = False):
        if free:
            return _p(NO_VAT, cell_r)
        return _p(format_money(v), cell_r) if v is not None else _p(MANAGER, vat_style)

    # the article column fits the longest article on one line; «Наименование» gives the room
    art_w, art_size = article_column([ln.article for ln in lines])
    widths = [art_w, COLS[1] - (art_w - COLS[0])] + COLS[2:]
    rows = [[Paragraph(h, head) for h in HEADERS]]
    for ln in lines:
        # A plain string cell never wraps, so the article stays one token for a reader and for text extraction.
        name_cell = [_p(ln.name, cell)]
        if ln.note:
            note = ln.note if ln.note.startswith(f"{ln.quantity} шт.") else f"{ln.quantity} шт. ({ln.note})"
            name_cell.append(_p(note, note_style))
        rows.append([ln.article, name_cell, _p(str(ln.quantity), cell_c), _p(format_money(ln.unit_price), cell_r),
                     _p(format_money(ln.sum), cell_r), vat_cell(ln.vat_amount, ln.vat_free)])
    rows.append(["", _p("Итого", bold_c), "", "", _p(format_money(total), bold_r),
                 _p(NO_VAT, bold_r) if all_free else
                 _p(format_money(vat_total), bold_r) if vat_total is not None else _p(MANAGER, vat_style)])
    if disc:
        pct = Decimal(str(discount["percent"])).normalize()
        code = f" {discount['code']}" if discount.get("code") else ""
        rows.append(["", _p(f"Скидка {pct} % по купону{code}", cell), "", "",
                     _p("-" + format_money(disc[0]), cell_r), _p(NO_VAT, cell_r) if all_free else _p(MANAGER, vat_style)])
        rows.append(["", _p("Итого со скидкой", bold_c), "", "", _p(format_money(disc[1]), bold_r), ""])
    grid_last = len(rows) - 1

    # the four lines of the template (verbatim), the catalog note, the signer: one last row of the table with no
    # borders, so the last item, «Итого», the terms and the signer always share the last page
    terms = [
        TAX_SENTENCE,
        payment_line(payment_terms),
        f"Срок поставки: {delivery_term or MANAGER}.",
        f"Срок действия коммерческого предложения - до "
        f"{valid_until.strftime('%d.%m.%Y') if valid_until else MANAGER}.",
    ]
    tail = [Spacer(1, 13.6)] + [_p(t, terms_style) for t in terms]
    gap = 57.5
    if vat_total is None:
        tail.append(_p(PRICE_SOURCE_SENTENCE.format(date=f"{(price_date or issue):%d.%m.%Y}"), src_style))
        gap -= 10
    elif card_vat_note:
        tail.append(_p(PRICE_VAT_SENTENCE.format(date=f"{(price_date or issue):%d.%m.%Y}", vat=card_vat_note),
                       src_style))
        gap -= 10
    tail += [Spacer(1, gap), SignBlock(TABLE_W, approved)]
    rows.append([tail, "", "", "", "", ""])
    last = len(rows) - 1
    n_tail = 1 + (2 if disc else 0)
    last_item = grid_last - n_tail

    table = Table(rows, colWidths=widths, repeatRows=1)
    table.setStyle(TableStyle([
        # page break rules: the header row repeats on each page (repeatRows); the last item row, the total rows, the
        # terms and the signer never split
        ("NOSPLIT", (0, max(1, last_item)), (-1, -1)),
        ("SPAN", (0, last), (-1, last)),
        ("FONTNAME", (0, 1), (0, grid_last), FONT),
        ("FONTSIZE", (0, 1), (0, grid_last), art_size),
        ("ALIGN", (0, 1), (0, grid_last), "CENTER"),
        ("GRID", (0, 0), (-1, grid_last), 0.5, colors.black),
        ("VALIGN", (0, 0), (-1, grid_last), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, grid_last), CELL_PAD),
        ("RIGHTPADDING", (0, 0), (-1, grid_last), CELL_PAD),
        ("LEFTPADDING", (2, 0), (2, 0), 1.5),  # «Кол-во» stays one token (the template wraps it; text search needs it)
        ("RIGHTPADDING", (2, 0), (2, 0), 1.5),
        ("TOPPADDING", (0, 0), (-1, 0), 2.25),
        ("BOTTOMPADDING", (0, 0), (-1, 0), 2.25),
        ("TOPPADDING", (0, 1), (-1, grid_last), 10.5),
        ("BOTTOMPADDING", (0, 1), (-1, grid_last), 10.5),
        ("VALIGN", (0, last), (-1, last), "TOP"),
        ("LEFTPADDING", (0, last), (-1, last), 0),
        ("RIGHTPADDING", (0, last), (-1, last), 0),
        ("TOPPADDING", (0, last), (-1, last), 0),
        ("BOTTOMPADDING", (0, last), (-1, last), 0),
    ]))
    story = [Spacer(1, 31.2), _p("Уважаемый заказчик!", big), Spacer(1, 11.9),
             _p(OFFER_SENTENCE, ParagraphStyle("offer", parent=big, leftIndent=21.0)), Spacer(1, 12.2), table]

    frame_bottom = PAGE_H - 757.0
    first = Frame(TABLE_X, frame_bottom, TABLE_W, _top(168.0) - frame_bottom, 0, 0, 0, 0, id="first")
    later = Frame(TABLE_X, frame_bottom, TABLE_W, _top(36.0) - frame_bottom, 0, 0, 0, 0, id="later")

    def on_first(canv, doc):
        _letterhead(canv, customer, client_name, issue, approved)

    doc = BaseDocTemplate(str(path), pagesize=A4, leftMargin=TABLE_X, rightMargin=PAGE_W - TABLE_X - TABLE_W,
                          topMargin=36, bottomMargin=frame_bottom,
                          title=f"Коммерческое предложение{'' if approved else ' (черновик)'} {kp_id}",
                          author="ПАО «Софтлайн»")
    doc.addPageTemplates([PageTemplate(id="first", frames=[first], onPage=on_first, autoNextPageTemplate="later"),
                          PageTemplate(id="later", frames=[later])])
    doc.build(story, canvasmaker=_canvas_class(kp_id, approved))
    total = disc[1] if disc else total
    return KPResult(path=str(path), kp_id=kp_id, total=total, lines=lines, vat_total=vat_total)
