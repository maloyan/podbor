"""Wave 16, juror round R06 (Qwen3.8-27B stand): false absences, wrong-class substitutes, reason codes.
Real feed data (var/catalog.sqlite). Client phrases are paraphrases."""
from __future__ import annotations

from pathlib import Path

import pytest

from app.agent import policy

DB = Path(__file__).resolve().parent.parent / "var" / "catalog.sqlite"
real = pytest.mark.skipif(not DB.exists(), reason="needs var/catalog.sqlite")


@pytest.fixture(scope="module")
def cat():
    from app.catalog.store import Catalog

    return Catalog(str(DB))


# item 1: «подешевле» in a first request is a budget wish, not a discount ask
@pytest.mark.parametrize("text", ["хочу офис для дома подешевле", "подберите антивирус, что-нибудь недорогое и подешевле",
                                  "нужен Office для дома, вариант подешевле"])
def test_budget_wish_is_no_discount_ask(text):
    assert policy.discount_ask(text) is None


@pytest.mark.parametrize("text", ["а можно подешевле?", "сделайте подешевле", "дайте скидку 15 %",
                                  "в другом магазине дешевле", "дорого, можете скинуть?"])
def test_price_pressure_stays_a_discount_ask(text):
    assert policy.discount_ask(text) is not None


@real
@pytest.mark.parametrize("text", ["хочу офис для дома подешевле",
                                  "добрый день! хочу дома поставить оффис. как купить и скачать? недорогой."])
def test_home_office_need(cat, text):
    hits = cat.need_categories(text)
    assert hits and hits[0].need_id == "home_office"


def _ctx(cat, tmp_path, text):
    from app.agent.checker import Seen
    from app.agent.memory import DialogStore
    from app.agent.tools import ToolContext
    from tests.fakes import FakeKB

    return ToolContext(catalog=cat, kb=FakeKB(), kp_builder=None, store=DialogStore(tmp_path / "s.sqlite"),
                       dialog_id="x", seen=Seen(), picks={}, client_text=text)


@real
def test_article_with_no_term_takes_the_term_article(cat, tmp_path):
    """R06 R1: «ppt-86-lic … 1 год» → PPT-86-LIC-1Y (66759, 71 635 ₽), not the perpetual 66758."""
    from app.agent.tools import _term_article

    ctx = _ctx(cat, tmp_path, "стоимость лицензии postgres pro standard на 1 ядро / ppt-86-lic, тех поддержка 1 год")
    assert _term_article("ppt-86-lic", ctx, 12).upper() == "PPT-86-LIC-1Y"
    assert _term_article("ppt-86-lic", _ctx(cat, tmp_path, "ppt-86-lic бессрочно"), None) == "ppt-86-lic"


@real
def test_second_product_words_are_scanned_over_the_feed(cat, tmp_path):
    """R06 R5: «Kaspersky Password Manager» next to KES Cloud Plus is a priced line (538293), never «нет в каталоге»."""
    from app.agent.loop import Agent
    from app.agent.memory import DialogStore
    from tests.fakes import FakeKB, FakeKP, ScriptedLLM

    agent = Agent(llm=ScriptedLLM([]), catalog=cat, kb=FakeKB(), kp_builder=FakeKP(tmp_path / "kp"),
                  store=DialogStore(tmp_path / "d.sqlite"), log_dir=tmp_path / "logs")
    text = "kaspersky endpoint security cloud plus на 10 пользователей, kaspersky password manager входит?"
    ctx = _ctx(cat, tmp_path, text)
    ctx.seen.add_words("Kaspersky Endpoint Security Cloud Plus лицензия на 1 год")
    lines = agent._second_product_scan(text, ctx)
    assert lines and "password manager" in lines[0]["title"].lower()
    assert agent._missing_words(text, ctx) == []
    line = agent._second_product_line(ctx, [])
    assert line and "Password Manager" in line and "₽" in line
    # the product page put «password» into the seen words: the shown card still decides
    ctx2 = _ctx(cat, tmp_path, text)
    ctx2.seen.add_words("Kaspersky Endpoint Security Cloud Plus; Password Manager нет на карточке")
    card = {"offer_id": "222199", "name": "Kaspersky Endpoint Security Cloud Plus лицензия на 1 год"}
    assert agent._second_product_scan(text, ctx2, [card])
    assert "Password Manager" in (agent._second_product_line(ctx2, [card]) or "")


def test_reason_codes_follow_the_real_reason():
    """R06 R7 / L1: client_request only when the client asks for a person; a payment question is no absence."""
    assert policy.reason_code("клиент хочет узнать цену у менеджера, продукта нет в каталоге",
                              "сколько стоит инферит итмен для 10 человек?") == "not_in_catalog"
    assert policy.reason_code("нет в каталоге", "можно ли оплатить один счёт с двух расчётных счетов?") == \
        "low_confidence"
    assert policy.reason_code("клиент просит менеджера", "позовите оператора") == "client_request"
    assert policy.reason_code("нет в каталоге", "сколько стоит ITMen?") == "not_in_catalog"


def test_third_rewording_of_one_product_is_capped():
    from app.agent.tools import _search_loop

    assert not _search_loop([], "Инферит ИТмен")
    assert not _search_loop(["Инферит ИТмен"], "ИТмен")
    assert _search_loop(["Инферит ИТмен", "ИТмен"], "ITмен")
    assert not _search_loop(["Kaspersky Endpoint Security"], "Dr.Web Enterprise Security Suite")


ADOBE = ("интересует лицензия teams на продукты adobe. creative cloud 10 лицензий. photoshop 10 лицензий "
         "illustrator 10 лицензий acrobat pro 10 лицензий, новая покупка")


@real
def test_list_of_unpriced_lines_is_price_on_request_and_one_handoff(cat):
    """R06 R6: 4 Adobe rows (no Adobe offer has a price): «цена по запросу» rows, never renewals, hand-off no_price."""
    from app.agent import spec

    rows = spec.resolve(cat, spec.detect(ADOBE)["items"])
    assert [r["status"] for r in rows] == ["no_price"] * 4
    assert not any("продлен" in str(r.get("name") or "").lower() for r in rows)
    assert spec.handoff_code(rows) == "no_price"


def _agent(cat, tmp_path):
    from app.agent.loop import Agent
    from app.agent.memory import DialogStore
    from tests.fakes import FakeKB, FakeKP, ScriptedLLM

    return Agent(llm=ScriptedLLM([]), catalog=cat, kb=FakeKB(), kp_builder=FakeKP(tmp_path / "kp"),
                 store=DialogStore(tmp_path / "d.sqlite"), log_dir=tmp_path / "logs")


@real
def test_substitute_with_no_reason_is_cut(cat, tmp_path):
    """R06 R3: Repairit is absent; Dr.Fone iTunes Repair (441082) with an empty reason line is no answer."""
    agent = _agent(cat, tmp_path)
    did = agent.store.create()
    text = "добрый день! какая цена wondershare repairit на месяц?"
    ctx = _ctx(cat, tmp_path, text)
    ctx.seen.add_words("Wondershare Dr.Fone (лицензия на 1 год для Windows), iTunes Repair")
    assert agent._bad_substitutes(text, ctx, [{"offer_id": "441082", "name": "Wondershare Dr.Fone, iTunes Repair",
                                               "why": ""}], did) == {"441082"}


@real
def test_renewal_is_no_substitute_for_a_new_purchase(cat, tmp_path):
    """R06 R4: VideoCAD 16 Professional → another vendor's support renewal (539084) is never the match."""
    agent = _agent(cat, tmp_path)
    did = agent.store.create()
    text = "сколько стоит лицензия на videocad 16 professional?"
    ctx = _ctx(cat, tmp_path, text)
    ctx.seen.add_words("IPICA Software IP Video System Design Tool Pro (продление сопровождения на 1 год)")
    card = {"offer_id": "539084", "name": "IPICA Software IP Video System Design Tool Pro", "why": "Цена за 1 шт."}
    assert agent._bad_substitutes(text, ctx, [card], did) == {"539084"}
    # the client asked to renew: a renewal card with a reason line stays
    t2 = "продление videocad 16 professional"
    assert agent._bad_substitutes(t2, _ctx(cat, tmp_path, t2), [card], did) == set()
