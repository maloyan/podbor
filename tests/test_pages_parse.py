"""Field extraction on 8 saved store.softline.ru pages (fetched 2026-11-26). Offline."""
from __future__ import annotations

import gzip
import json
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from app.pages import ProductPage, ProductPages, compare_with_feed

FIX = Path(__file__).parent / "fixtures" / "pages"
INDEX: dict[str, str] = json.loads((FIX / "index.json").read_text())
BASE = "https://store.softline.ru"
URL = {
    "kes": f"{BASE}/kaspersky/kl4867lakds-4845/",
    "drweb_box": f"{BASE}/drweb/bbz-c-12m-5-a3-5314/",
    "astra": f"{BASE}/astralinux/tc1000x8600digsktws00-st36-482096/",
    "ms_office": f"{BASE}/microsoft/ep2-06797-473568/",
    "r7": f"{BASE}/novcommtech/r7dt1y001-267672/",
    "lenovo": f"{BASE}/lenovo/82x7004bps-436655/",
    "finereader": f"{BASE}/contentai/cr15-1s5w01-360458/",
    "alt": f"{BASE}/basealt/alt11-0100w1-494452/",
}


def fixture_transport(calls: list[str] | None = None) -> httpx.MockTransport:
    def handler(req: httpx.Request) -> httpx.Response:
        if calls is not None:
            calls.append(str(req.url))
        fn = INDEX.get(str(req.url))
        if fn is None:
            return httpx.Response(404, content=b"<html>not found</html>")
        return httpx.Response(200, content=gzip.decompress((FIX / fn).read_bytes()))

    return httpx.MockTransport(handler)


@pytest.fixture(scope="module")
def pages(tmp_path_factory) -> dict[str, ProductPage]:
    pp = ProductPages(tmp_path_factory.mktemp("c") / "p.sqlite", transport=fixture_transport(), min_interval_s=0)
    out = {k: pp.get(u) for k, u in URL.items()}
    assert all(out.values())
    return out


def test_kes_band_licence(pages):
    p = pages["kes"]
    assert p.title.startswith("Kaspersky Endpoint Security для бизнеса Расширенный")
    assert p.price == Decimal("7703.10") and p.currency == "RUB" and p.price_unit_text == "₽/шт"
    assert p.price_total_text == "77 031 ₽"
    assert (p.quantity_min, p.quantity_max) == (10, 14)
    assert p.quantity_bands[1] == {"min": 15, "max": 19, "url": f"{BASE}/kaspersky/kl4867lamds-4846/", "can_buy": True}
    assert "Срок доставки: от 5 дней" in p.delivery_text
    assert "Поставка в электронном виде. Срок доставки: от 1 рабочего дня" in p.delivery_text
    assert p.buyer_text.startswith("Доступно только юридическим лицам и ИП")
    assert "лицензируется по числу узлов" in p.licensing_rules
    assert p.licensing_url == f"{BASE}/kaspersky/kaspersky-endpoint-security-dlya-biznesa-rasshirennyiy/"
    assert len(p.licensing_rules) <= 3002 and "\n\n" in p.licensing_rules
    assert p.system_requirements == "Системные требования ПО\nОперационная система: Windows"
    assert "комплексное усиленное решение" in p.description
    assert p.versions_compare[1] == ["Цена", "77 031 ₽", "104 616 ₽"]
    assert p.specs["К-во узлов"] == "от 10 до 14" and p.specs["Срок действия"] == "24 мес."
    # The page header and JSON-LD say KL4867RAKDS (= feed vendorCode); the characteristics block
    # says KL4867LAKDS. article takes the header, specs keep the block as the page states it.
    assert p.vendor == "«Лаборатория Касперского»" and p.article == "KL4867RAKDS"
    assert p.specs["Артикул"] == "KL4867LAKDS"
    assert p.breadcrumbs == ["Антивирусы и безопасность", "Антивирусы для организаций",
                             "Kaspersky Endpoint Security для бизнеса Расширенный"]
    assert p.fetched_at and p.http_status == 200 and p.stale is False


def test_drweb_box_has_no_licensing_tab(pages):
    p = pages["drweb_box"]
    assert p.price == Decimal("11330")
    assert p.licensing_rules is None and p.licensing_url is None
    assert "курьером или в ПВЗ" in p.delivery_text and "5‒14 раб.дн." in p.delivery_text
    assert p.buyer_text.startswith("Доступно только юридическим лицам")
    assert not any(f.kind == "licensing" for f in p.facts())


def test_astra_support_certificate(pages):
    p = pages["astra"]
    assert p.price == Decimal("12600")
    assert "лицензируется на рабочую станцию, физический сервер до 2 сокетов" in p.licensing_rules
    assert "Операционная система: Linux" in p.system_requirements
    assert "Срок доставки: от 14 дней" in p.delivery_text
    assert p.specs["Конечный пользователь"] == "Юрлицо"


def test_microsoft_office_home(pages):
    p = pages["ms_office"]
    assert p.price == Decimal("16580")
    assert "от 5 минут" in p.delivery_text
    assert p.buyer_text is None  # the page shows no buyer restriction
    assert p.versions_compare and len(p.versions_compare) <= 30
    assert p.licensing_rules is None


def test_request_price_page(pages):
    p = pages["r7"]
    assert p.request_price is True and p.price is None and p.price_unit_text is None
    assert "мы не можем сказать точную цену" in p.request_price_text
    assert "Десктопная версия. Лицензируется по количеству пользователей." in p.licensing_rules
    assert p.delivery_text == "Особенности доставки: Срок доставки: 1-3 раб.дн. Softline."
    price_fact = [f for f in p.facts() if f.kind == "price"][0]
    assert price_fact.text.startswith("Запросить цену")
    assert compare_with_feed(p, Decimal("0"))["status"] == "request_price_ok"
    assert compare_with_feed(p, Decimal("100"))["agree"] is False


def test_hardware_has_no_family_page(pages):
    p = pages["lenovo"]
    assert p.family_url is None  # breadcrumbs end at a category
    assert p.price == Decimal("59389")
    assert "бесплатно курьером" in p.delivery_text
    assert p.specs and len(p.specs) > 20
    assert p.system_requirements is None and p.licensing_rules is None


def test_subscription_finereader(pages):
    p = pages["finereader"]
    assert p.price == Decimal("4587")
    assert p.licensing_rules and "лиценз" in p.licensing_rules.lower()
    assert p.versions_compare and len(p.versions_compare) > 5
    assert "до 3 раб.дн." in p.delivery_text


def test_os_alt(pages):
    p = pages["alt"]
    assert p.price == Decimal("3040")
    assert p.breadcrumbs[-1] == "Альт Рабочая станция 11"
    assert p.licensing_rules is None


def test_facts_shape(pages):
    for p in pages.values():
        facts = p.facts()
        assert facts
        for f in facts:
            assert len(f.text) <= 402 and f.url.startswith(BASE) and f.fetched_at
    kinds = {f.kind for f in pages["kes"].facts()}
    assert {"price", "quantity", "delivery", "buyer", "licensing", "requirements", "description"} <= kinds


def test_answer_snippets(pages):
    s = pages["kes"].answer_snippets("как лицензируется: на пользователя или на устройство?")
    assert s[0].section == "Правила лицензирования" and "по числу узлов" in s[0].text
    s = pages["lenovo"].answer_snippets("сколько ждать доставку?", k=1)
    assert s[0].section == "Доставка"
    assert pages["kes"].answer_snippets("") == []


def test_compare_with_feed_drift(pages):
    c = compare_with_feed(pages["ms_office"], Decimal("16547"))
    assert c["status"] == "match" and c["diff_pct"] == 0.2
    c = compare_with_feed(pages["ms_office"], Decimal("15000"))
    assert c["status"] == "drift" and c["agree"] is False
    assert compare_with_feed(pages["kes"], None)["status"] == "priced_only_page"
