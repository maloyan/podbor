"""Parsers for two kinds of store.softline.ru pages.

* Offer page (one SKU, the URL in the feed): JSON-LD Product, price per unit, quantity
  counter, «Характеристики», «Доставка и оплата», short description card, FAQ.
* Product family page (the last breadcrumb link, for example
  /kaspersky/kaspersky-endpoint-security-dlya-biznesa-rasshirennyiy/): the tab
  «Схемы лицензирования» (data-tab="license"), the long description and the edition
  comparison table. The licensing rules live ONLY on the family page; the offer page has
  no licensing tab. Both are server-rendered: no JavaScript or XHR is needed.

Every field is optional. A missing block gives None, never invented text.
"""
from __future__ import annotations

import html as htmllib
import json
import re
from decimal import Decimal, InvalidOperation
from urllib.parse import urljoin, urlsplit

from app.pages.dom import Node, parse_html

LIMITS = {"licensing_rules": 3000, "system_requirements": 2000, "description": 3000}
MAX_COMPARE_ROWS = 30


def clip(text: str | None, n: int) -> str | None:
    if not text:
        return None
    text = text.strip()
    if len(text) <= n:
        return text
    head = text[:n]
    cut = head.rfind("\n\n")
    if cut < n * 0.6:
        cut = head.rfind(". ") + 1
    if cut < n * 0.6:
        cut = head.rfind(" ")
    return head[:cut].rstrip() + " …"


def _num(text: str | None) -> Decimal | None:
    if not text:
        return None
    t = re.sub(r"[\s ]", "", text).replace(",", ".")
    m = re.search(r"\d+(?:\.\d+)?", t)
    if not m:
        return None
    try:
        return Decimal(m.group(0))
    except InvalidOperation:
        return None


def _jsonld(root: Node) -> tuple[dict | None, dict | None]:
    product = faq = None
    for s in root.find_all("script", type="application/ld+json"):
        raw = "".join(c for c in s.children if isinstance(c, str))
        try:
            data = json.loads(raw)
        except ValueError:
            continue
        items = data.get("@graph", [data]) if isinstance(data, dict) else data
        for it in items if isinstance(items, list) else []:
            if not isinstance(it, dict):
                continue
            if it.get("@type") == "Product" and product is None:
                product = it
            elif it.get("@type") == "FAQPage" and faq is None:
                faq = it
    return product, faq


def _tab(root: Node, name: str) -> Node | None:
    for n in root.find_all("li", data_tab=name):
        if "b-product__content-item" in n.classes:
            return n
    return None


def _clean_html_text(s: str) -> str:
    return re.sub(r"\s+", " ", htmllib.unescape(re.sub(r"<[^>]+>", " ", s))).strip()


def breadcrumbs(root: Node) -> list[tuple[str, str]]:
    ul = root.find("ul", cls="b-breadcrumbs__list")
    if ul is None:
        return []
    out = []
    for a in ul.find_all("a", cls="b-breadcrumbs__item-link"):
        name = a.text(blocks=False)
        if name:
            out.append((name, a.attrs.get("href", "")))
    return out


def family_url_for(offer_url: str, crumbs: list[tuple[str, str]]) -> str | None:
    """The family page = last breadcrumb, only when it sits under the same vendor segment.

    Hardware offers end their breadcrumbs at a category (/computers/notebook/), which has
    no licensing tab, so they get None.
    """
    if not crumbs:
        return None
    href = crumbs[-1][1]
    absu = urljoin(offer_url, href)
    a, b = urlsplit(offer_url), urlsplit(absu)
    if a.netloc != b.netloc:
        return None
    seg_a = [s for s in a.path.split("/") if s]
    seg_b = [s for s in b.path.split("/") if s]
    if len(seg_b) != 2 or not seg_a or seg_a[0] != seg_b[0] or a.path == b.path:
        return None
    return f"https://{b.netloc}{b.path}"


def _specs(root: Node) -> tuple[dict[str, str], list[tuple[str, list[tuple[str, str]]]]]:
    flat: dict[str, str] = {}
    groups = []
    tab = _tab(root, "properties") or root
    for box in tab.find_all("div", cls="b-product-specs"):
        title_node = box.find(cls="b-product-specs__title")
        title = title_node.text(blocks=False) if title_node else ""
        rows = []
        for item in box.find_all("li", cls="b-product-specs__item"):
            lab = item.find(cls="b-product-specs__label")
            val = item.find(cls="b-product-specs__value")
            if not lab or not val:
                continue
            k, v = lab.text(blocks=False), val.text(blocks=False)
            if not k or not v:
                continue
            rows.append((k, v))
            flat[k] = f"{flat[k]}; {v}" if k in flat and v not in flat[k] else v
        groups.append((title, rows))
    return flat, groups


def _delivery(root: Node, specs: dict[str, str]) -> str | None:
    parts = []
    tab = _tab(root, "delivery")
    if tab is not None:
        for row in tab.find_all(cls="b-delivery-details-table__row"):
            t = row.find(cls="b-delivery-details-table__title")
            v = row.find(cls="b-delivery-details-table__value")
            if t and v and v.text(blocks=False):
                parts.append(f"{t.text(blocks=False)} {v.text(blocks=False)}")
    if specs.get("Особенности доставки"):
        parts.append(f"Особенности доставки: {specs['Особенности доставки']}")
    if not parts:
        return None
    return ". ".join(p.rstrip(".") for p in parts) + "."


def _buyer(root: Node) -> str | None:
    for n in root.find_all(cls="b-notification__content"):
        t = n.text(blocks=False)
        if t.startswith("Доступно только"):
            return t
    for n in root.find_all("p") + root.find_all("div"):
        if len(n.children) == 1 and isinstance(n.children[0], str):
            t = n.text(blocks=False)
            if t.startswith("Доступно только"):
                return t
    return None


def _compare_table(node: Node | None) -> list[list[str]] | None:
    if node is None:
        return None
    rows: list[list[str]] = []
    table = node.find(cls="b-comparison-table")
    if table is not None:
        for r in table.find_all(cls="b-comparison-table__row"):
            cells = [c.text(blocks=False) for c in r.children
                     if isinstance(c, Node) and "b-comparison-table__cell" in c.classes]
            cells = [re.sub(r"\s*(В корзину|Перейти)\b", "", c).strip() for c in cells]
            if any(cells):
                rows.append(cells)
    else:
        t = node.find("table")
        if t is None:
            return None
        for tr in t.find_all("tr"):
            cells = [c.text(blocks=False).replace("­", "") for c in tr.children
                     if isinstance(c, Node) and c.tag in ("td", "th")]
            if any(cells):
                rows.append(cells)
    return rows[:MAX_COMPARE_ROWS] or None


def _section_after_heading(node: Node | None, pattern: str) -> str | None:
    """Text of the section under a heading that matches pattern, until the next heading."""
    if node is None:
        return None
    text = node.text()
    lines = text.split("\n")
    rx = re.compile(pattern, re.I)
    for i, ln in enumerate(lines):
        if rx.search(ln) and len(ln) < 80:
            body = []
            for nxt in lines[i + 1:]:
                if nxt and len(nxt) < 60 and not nxt.startswith("•") and not nxt.endswith((".", ";", ",", ":")) \
                        and body and body[-1] == "":
                    break  # looks like the next heading
                body.append(nxt)
            out = "\n".join(body).strip()
            if out:
                return out
    return None


def parse_offer(html: str, url: str) -> dict:
    root = parse_html(html)
    product, faq = _jsonld(root)
    out: dict = {"url": url}
    offers = (product or {}).get("offers") or {}
    if isinstance(offers, list):
        offers = offers[0] if offers else {}

    out["title"] = (product or {}).get("name")
    if not out["title"]:
        h1 = root.find("h1")
        out["title"] = h1.text(blocks=False) if h1 else None
    brand = (product or {}).get("brand")
    out["vendor"] = brand.get("name") if isinstance(brand, dict) else brand
    code = root.find(cls="js-code-value")
    out["article"] = (code.text(blocks=False) if code else None) or (product or {}).get("sku")

    crumbs = breadcrumbs(root)
    out["breadcrumbs"] = [c[0] for c in crumbs] or None
    out["family_url"] = family_url_for(url, crumbs)

    # Price. «Запросить цену» pages have a b-call-price block and no price.
    call = root.find(cls="b-call-price")
    if call is not None:
        out["request_price"] = True
        p = call.find("p")
        out["request_price_text"] = p.text(blocks=False) if p else None
    else:
        one = root.find(cls="js-price-by-one")
        if one is not None:
            out["price"] = _num(one.text(blocks=False))
            parent = one.parent
            unit = parent.text(blocks=False).replace(one.text(blocks=False), "").strip() if parent else ""
            out["price_unit_text"] = unit or None
        elif offers.get("price") not in (None, "", "0"):
            out["price"] = _num(str(offers.get("price")))
        cur = root.find(cls="b-purchase-settings__buy-price-current")
        if cur is not None and cur.text(blocks=False):
            t = cur.text(blocks=False)
            out["price_total_text"] = t if "₽" in t else t + " ₽"
    out["currency"] = offers.get("priceCurrency")
    out["availability"] = offers.get("availability")
    eq = offers.get("eligibleQuantity") or {}
    if isinstance(eq, dict):
        out["quantity_min"] = eq.get("minValue")
        out["quantity_max"] = eq.get("maxValue")

    wrap = root.find(id="product_counter_wrapper")
    if wrap is not None and wrap.attrs.get("data-range-products"):
        try:
            seen: dict[tuple, dict] = {}
            for b in json.loads(wrap.attrs["data-range-products"]):
                if not isinstance(b, dict):
                    continue
                key = (b.get("minQuantity"), b.get("maxQuantity"))
                row = {"min": key[0], "max": key[1], "url": urljoin(url, b.get("link", "")),
                       "can_buy": bool(b.get("canBuy"))}
                if key not in seen or (row["can_buy"] and not seen[key]["can_buy"]):
                    seen[key] = row
            bands = list(seen.values())[:30]
            out["quantity_bands"] = bands if len(bands) > 1 else None
        except ValueError:
            pass

    specs, groups = _specs(root)
    out["specs"] = specs or None
    if not out.get("article") and specs.get("Артикул"):
        out["article"] = specs["Артикул"]

    req = []
    for title, rows in groups:
        if re.search(r"(?i)системные требования|требования к", title):
            req.append(title + "\n" + "\n".join(f"{k}: {v}" for k, v in rows))
    desc_card = root.find(id="description-block")
    desc_node = desc_card.find(cls="b-tab-card__content") if desc_card else None
    sec = _section_after_heading(desc_node, r"системные требования|требования к (системе|оборудованию)")
    if sec:
        req.append(sec)
    out["system_requirements"] = clip("\n\n".join(req), LIMITS["system_requirements"]) if req else None

    desc = desc_node.text() if desc_node is not None else None
    if not desc and product and product.get("description"):
        desc = _clean_html_text(product["description"])
    out["description"] = clip(desc, LIMITS["description"])

    out["delivery_text"] = _delivery(root, specs)
    out["buyer_text"] = _buyer(root)
    out["versions_compare"] = _compare_table(_tab(root, "comparing"))
    out["faq"] = _faq(faq)

    # When the URL is itself a family page, its own licensing tab counts.
    fam = parse_family_root(root) if _tab(root, "license") is not None else {}
    if fam.get("licensing_rules"):
        out["licensing_rules"] = fam["licensing_rules"]
        out["licensing_url"] = url
    return out


def _faq(faq: dict | None) -> list[dict] | None:
    if not faq:
        return None
    out = []
    for q in faq.get("mainEntity") or []:
        if not isinstance(q, dict):
            continue
        a = (q.get("acceptedAnswer") or {}).get("text")
        if q.get("name") and a:
            out.append({"q": _clean_html_text(q["name"]), "a": _clean_html_text(a)})
    return out[:20] or None


def parse_family(html: str) -> dict:
    return parse_family_root(parse_html(html))


def parse_family_root(root: Node) -> dict:
    out: dict = {}
    lic = _tab(root, "license")
    if lic is not None:
        out["licensing_rules"] = clip(lic.text(), LIMITS["licensing_rules"])
    desc = _tab(root, "description")
    if desc is not None:
        out["description"] = clip(desc.text(), LIMITS["description"])
        out["versions_compare"] = _compare_table(desc)
        out["system_requirements"] = clip(
            _section_after_heading(desc, r"^системные требования|требования к (системе|оборудованию)"),
            LIMITS["system_requirements"])
    _, faq = _jsonld(root)
    out["faq"] = _faq(faq)
    return {k: v for k, v in out.items() if v}


def merge(offer: dict, family: dict | None, family_url: str | None) -> dict:
    """Offer fields win; the family page fills the gaps (licensing, long description, compare table)."""
    out = dict(offer)
    if not family:
        return out
    if family.get("licensing_rules") and not out.get("licensing_rules"):
        out["licensing_rules"] = family["licensing_rules"]
        out["licensing_url"] = family_url
    for k in ("versions_compare", "faq"):
        if not out.get(k) and family.get(k):
            out[k] = family[k]
    if family.get("system_requirements"):
        own = out.get("system_requirements")
        out["system_requirements"] = clip(
            (own + "\n\n" if own else "") + family["system_requirements"], LIMITS["system_requirements"])
    if family.get("description") and len(out.get("description") or "") < 300:
        out["description"] = family["description"]
    return out
