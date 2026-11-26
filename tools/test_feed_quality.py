"""Tests of tools/feed_quality.py: each detector finds a planted case; the real fixture feed runs end to end.

Run: uv run pytest tools/test_feed_quality.py
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, ROOT)

import feed_quality as fq

FIXTURE = os.path.join(ROOT, "tests", "fixtures", "feed_small.xml")

PLANTED = """<?xml version="1.0" encoding="UTF-8"?>
<yml_catalog date="2026-11-25 14:12"><shop><categories>
<category id="1">Программы</category>
<category id="2" parentId="1">Антивирусы</category>
<category id="3" parentId="2">\u200bContentReader Server</category>
<category id="4" parentId="1">Российские антивирусы (Импортозамещение)</category>
</categories><offers>
<offer id="10" available="true"><name>Vendor A Product One (лицензия на 1 год для коммерческих организаций),</name>
 <vendor>Vendor A</vendor><vendorCode>A-1</vendorCode><url>https://store.softline.ru/vendora/a-1-10/</url>
 <price>100</price><oldprice>0.00</oldprice><categoryId>2</categoryId><description>Тип лицензии: подписка • Минимальная покупка: от 1 шт.</description>
 <param name="Версия">другое или отсутствует</param><param name="Тип продукта">софт</param></offer>
<offer id="11" available="false"><name>Vendor B Tool (лицензия</name>
 <vendor>Vendor B</vendor><vendorCode></vendorCode><url>https://store.softline.ru/vendorb/-11/</url>
 <price>50</price><categoryId>2</categoryId><description>Тип лицензии: подписка</description>
 <param name="Версия">другое или отсутствует</param><param name="Тип продукта">софт</param></offer>
<offer id="12" available="true"><name>Kaspersky Endpoint Security для бизнеса Стандартный</name>
 <vendor>«Лаборатория Касперского»</vendor><vendorCode>KL1</vendorCode><url>https://store.softline.ru/kaspersky/kl1-12/</url>
 <price>200</price><categoryId>2</categoryId><sales_notes>Кол-во от 10 до 14 шт.</sales_notes><description>x</description>
 <param name="К-во узлов">10</param><param name="К-во узлов">14</param><param name="Тип продукта">софт</param></offer>
<offer id="13" available="true"><name>Kaspersky Endpoint Security для бизнеса Стандартный</name>
 <vendor>«Лаборатория Касперского»</vendor><vendorCode>KL2</vendorCode><url>https://store.softline.ru/kaspersky/kl2-13/</url>
 <price>190</price><categoryId>2</categoryId><sales_notes>Кол-во от 15 до 19 шт.</sales_notes><description>x</description>
 <param name="К-во узлов">15</param><param name="К-во узлов">19</param><param name="Тип продукта">софт</param></offer>
<offer id="14" available="false"><name>Kaspersky Endpoint Security для бизнеса Стандартный</name>
 <vendor>«Лаборатория Касперского»</vendor><vendorCode></vendorCode><url>https://store.softline.ru/kaspersky/-14/</url>
 <price>0.00</price><categoryId>2</categoryId><sales_notes>Кол-во от 15 до 19 шт.</sales_notes><description>x</description>
 <param name="К-во узлов">15</param><param name="К-во узлов">19</param><param name="Тип продукта">софт</param></offer>
<offer id="15" available="true"><name>АСКОН Компaс-3D  Home &amp;amp; Office</name>
 <vendor>O&amp;amp;O Software</vendor><vendorCode>ASC-1</vendorCode><url>https://store.softline.ru/ascon/asc-1-15/</url>
 <price>300</price><oldprice>350</oldprice><categoryId>2</categoryId><description>Тип лицензии: полная версия</description>
 <param name="Номер записи в реестре отечественного ПО">1234</param><param name="Тип продукта">софт</param></offer>
<offer id="16" available="true"><name>Моноблок Test 512 ΓБ</name>
 <vendor>Test HW</vendor><vendorCode>HW-1</vendorCode><url>https://store.softline.ru/testhw/hw-1-16/</url>
 <price>1000</price><categoryId>2</categoryId><description>15.6in • 8 ГБ</description>
 <param name="Тип продукта">электроника</param></offer>
</offers></shop></yml_catalog>
"""


@pytest.fixture()
def planted(tmp_path):
    p = tmp_path / "feed.xml"
    p.write_text(PLANTED, encoding="utf-8")
    return fq.parse_feed(str(p))


def ids(examples):
    return {e.get("id") for e in examples}


def test_parse(planted):
    assert planted.date == "2026-11-25 14:12"
    assert len(planted.offers) == 7
    assert planted.offers[0].params["Версия"] == ["другое или отсутствует"]
    assert planted.offers[1].oldprice is None and planted.offers[0].oldprice == "0.00"


def test_cut_name(planted):
    r = fq.f_cut_names(planted)
    assert r["ends_with_comma"] == 1 and r["unclosed_bracket"] == 1 and r["count"] == 2


def test_empty_article(planted):
    r = fq.f_empty_article(planted)
    assert r["count"] == 2 and r["priced_empty"] == 1
    assert ids(r["examples"]) == {"11"}


def test_zero_price_twin(planted):
    r = fq.f_zero_twins(planted)
    assert r["count"] == 1 and r["groups"] == 1
    assert "14" in ids(r["examples"]) and "13" in ids(r["examples"])


def test_same_names_band_only(planted):
    r = fq.f_same_names(planted)
    assert r["name_groups_total"] == 1
    # 12, 13, 14: one name, nothing differs but the band, the article, the price and the flag
    assert r["band_only_groups"] == 1 and r["band_only_offers"] == 3
    assert r["kaspersky_endpoint_offers_in_band_only_groups"] == 3 and r["identical_groups"] == 0


def test_placeholder_param(planted):
    r = fq.f_placeholder_params(planted, min_offers=1)
    names = {row["param"]: row for row in r["params_under_10pct"]}
    assert names["Версия"]["real_values"] == 0 and names["Версия"]["offers_with_param"] == 2


def test_lookalike_letter_and_noise(planted):
    r = fq.f_text_noise(planted)
    assert r["mixed_script_names"] == 1
    assert r["mixed_top_words"][0][0] == "Компaс"
    assert r["greek_letters"] == 1
    assert r["html_entities_in_names"] == 1 and r["html_entities_in_vendor"] == 1
    assert r["double_spaces"] == 1
    assert fq.odd_letters("Компaс") == "«Компaс»: a (латиница)"


def test_priced_unavailable_and_oldprice(planted):
    r = fq.f_priced_unavailable(planted)
    assert r["count"] == 1 and r["base"] == 6 and r["available_without_price"] == 0
    o = fq.f_oldprice(planted)
    assert o["oldprice_tags"] == 2 and o["count"] == 1 and o["oldprice_positive"] == 1


def test_russian_and_categories(planted):
    r = fq.f_russian(planted)
    assert r["registry_filled"] == 1
    kas = next(v for v in r["vendors"] if v["vendor"] == "«Лаборатория Касперского»")
    assert kas["offers"] == 3 and kas["with_registry_number"] == 0 and kas["in_import_categories"] == 0
    assert {c["id"]: c["offers"] for c in r["import_categories"]}[4] == 0
    c = fq.f_categories(planted)
    assert c["hidden_chars"] == 1 and c["level3_with_offers"] == 0 and c["categories_with_offers"] == 1


def test_descriptions_and_urls(planted):
    assert fq.is_generated("Тип лицензии: подписка • Минимальная покупка: от 1 шт.")
    assert not fq.is_generated("Программа для защиты почтовых серверов от спама и вирусов. " * 5)
    u = fq.f_urls(planted)
    assert u["count"] == 2  # /vendorb/-11/ and /kaspersky/-14/


def test_chats_never_leak_text(tmp_path, planted):
    d = tmp_path / "chats"
    d.mkdir()
    secret = "секретная фраза клиента про касперский"
    (d / "a.txt").write_text(f"#1 [Цена] [store.softline.ru/kaspersky/kl1-12/] {secret}\n\n", encoding="utf-8")
    recs = fq.read_chats(str(d))
    assert recs[0]["id"] == "1" and recs[0]["url"] == "store.softline.ru/kaspersky/kl1-12/"
    v = fq.f_vendor_demand(planted, recs, None)
    assert v["top_vendors"][0]["vendor"] == "«Лаборатория Касперского»"
    assert secret not in json.dumps(v, ensure_ascii=False)


def test_fixture_end_to_end(tmp_path):
    out, js = tmp_path / "r.md", tmp_path / "r.json"
    chats = tmp_path / "chats"
    chats.mkdir()
    (chats / "a.txt").write_text("#7 [Цена] [store.softline.ru/] текст клиента астра\n", encoding="utf-8")
    rc = fq.main(["--feed", FIXTURE, "--catalog", "", "--pages", "", "--chats", str(chats), "--out", str(out), "--json", str(js)])
    assert rc == 0
    res = json.loads(js.read_text(encoding="utf-8"))
    f = res["findings"]
    import re  # noqa: PLC0415
    n_offers = len(re.findall(r"<offer[\s>]", Path(FIXTURE).read_text(encoding="utf-8")))  # the shared fixture grows
    assert res["summary"]["offers"] == n_offers > 0
    assert f["cut_names"]["count"] > 0 and f["empty_article"]["count"] > 0
    assert f["placeholder_params"]["params_under_10pct"]  # «Компоненты пакетов» and others are empty in the fixture too
    assert all(v["severity"] in ("высокая", "средняя", "низкая") for v in f.values())
    text = out.read_text(encoding="utf-8")
    assert "## Находки по важности" in text and "## Как пересчитать" in text
    assert "текст клиента" not in text and "текст клиента" not in js.read_text(encoding="utf-8")
