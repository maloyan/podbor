"""Wave 4: the shop owner's rules of the kick-off (2026-11-26), each enforced by code. Scripted fake model, no network.

A1 operator on request, A2 low confidence → operator offer, A3 stock rule, A4 the 5 % coupon, A5 hard cases with
the owner's wording, A6 the card with the buy link and the «how to buy» steps, A7 the AI disclaimer, A8 the
Telegram notice, C the first reaction.
"""
import asyncio
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.agent import policy
from app.agent.checker import Seen, check_answer
from app.agent.loop import Agent
from app.agent.memory import DialogStore
from app.agent.notify import TelegramNotifier
from app.agent.render import render_card
from app.api.main import create_app
from app.kp.kp import KPItem, build_kp, discount_rows
from tests.fakes import FakeCatalog, FakeKB, FakeKP, ScriptedLLM, tool

OWNER = "менеджер свяжется с вами и подготовит коммерческое предложение"
MANAGER = "менеджер"  # wave 8 (item 7e): one closing line per reason class; a КП is promised only for a tender


def make_agent(tmp_path, script, notifier=None, kb=None):
    llm = ScriptedLLM(script)
    agent = Agent(llm=llm, catalog=FakeCatalog(), kb=kb or FakeKB(), kp_builder=FakeKP(tmp_path / "kp"),
                  store=DialogStore(tmp_path / "d.sqlite"), log_dir=tmp_path / "logs",
                  notifier=notifier or TelegramNotifier(None, None))
    return agent, llm


async def collect(agent, did, msg, page_url=None):
    return [e async for e in agent.run_turn(did, msg, page_url)]


def answer(ev):
    return [e.data for e in ev if e.type == "answer"][0]


def did_of(ev):
    return [e.data for e in ev if e.type == "done"][0]["dialog_id"]


def q(text, **kw):
    return {"text": text, "cards": [], "quick_replies": [], "sources": [], "handoff": False, **kw}


# ---------------------------------------------------------------- A1 operator on request

@pytest.mark.parametrize("text", ["оператор", "Позвать оператора", "позовите человека", "менеджера позовите",
                                  "хочу поговорить с живым человеком", "соедините с менеджером"])
def test_operator_words_are_detected(text):
    assert policy.wants_operator(text)


@pytest.mark.parametrize("text", ["нужна лицензия для 50 человек", "какой оператор ЭДО вы используете?",
                                  "менеджер прислал счёт, где ключ?", "Касперский на 50 ПК",
                                  "можно купить для сотрудников?"])
def test_operator_false_positives(text):
    assert not policy.wants_operator(text)


async def test_operator_words_in_message_hand_off_with_no_model_call(tmp_path):
    agent, llm = make_agent(tmp_path, [])  # an empty script: any model call fails the test
    ev = await collect(agent, None, "менеджера позовите")
    ans = answer(ev)
    assert ans["handoff"] is True and ans["handoff_code"] == "client_request"
    assert ans["text"].startswith("Передал диалог оператору")
    d = agent.store.get(did_of(ev))
    assert d["status"] == "handoff" and d["handoff_code"] == "client_request" and llm.seen == []


def test_operator_endpoint_queues_dialog_with_summary_and_no_model_call(tmp_path, monkeypatch):
    monkeypatch.setenv("MANAGER_TOKEN", "t-manager")
    script = [[tool("pick_offer", line_id="kes-std", quantity=60, slots={"license_kind": "new"})],
              q("Подходит эта позиция.", cards=["1002"])]
    agent, llm = make_agent(tmp_path, script)
    web = tmp_path / "web"
    web.mkdir()
    client = TestClient(create_app(agent=agent, web_dir=web))
    r = client.post("/api/chat", json={"message": "KES стандартный на 60 узлов"})
    did = [ln for ln in r.text.splitlines() if '"dialog_id"' in ln][0].split('"dialog_id": "')[1].split('"')[0]
    calls = len(llm.seen)
    key = agent.store.dialog_key(did)
    assert client.post(f"/api/dialogs/{did}/operator").status_code == 403  # wave 7: strict keys by default
    r = client.post(f"/api/dialogs/{did}/operator", headers={"X-Dialog-Key": key})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["handoff"] is True and body["handoff_code"] == "client_request" and "оператору" in body["text"]
    assert len(llm.seen) == calls  # no model call
    queue = client.get("/api/manager/queue", headers={"X-Manager-Token": "t-manager"}).json()["dialogs"]
    assert queue[0]["id"] == did and queue[0]["handoff_code"] == "client_request"
    summ = agent.store.get(did)["handoff_summary"]
    assert "159 000 ₽" in summ and "KES стандартный на 60 узлов" in summ  # offered position with total, last question
    assert client.post("/api/dialogs/nope/operator").status_code == 404


# ---------------------------------------------------------------- A2 confidence

def test_confidence_levels():
    c = policy.confidence
    assert c([], None, has_cards=True, is_question=False, handoff=False, has_kb_source=False) == "high"
    assert c(["checker_retry"], None, has_cards=True, is_question=False, handoff=False, has_kb_source=False) == "medium"
    assert c(["checker_retry", "bad_picks"], None, has_cards=True, is_question=False, handoff=False,
             has_kb_source=False) == "low"
    assert c([], "low", has_cards=True, is_question=False, handoff=False, has_kb_source=False) == "low"
    assert c(["kb_miss"], None, has_cards=False, is_question=False, handoff=False, has_kb_source=False) == "low"


async def test_kb_miss_offers_operator_not_handoff(tmp_path):
    script = [[tool("kb_search", query="подарочные карты зарубежных магазинов")],
              q("Точного ответа на этот вопрос в базе знаний у меня нет.")]
    agent, _ = make_agent(tmp_path, script)
    ev = await collect(agent, None, "продаёте подарочные карты зарубежных магазинов")
    ans = answer(ev)
    assert ans["handoff"] is False and ans["confidence"] == "low"
    assert ans["text"].endswith(policy_offer()) and "Позвать оператора" in ans["quick_replies"]
    msgs = agent.store.messages(did_of(ev))
    assert msgs[-1]["meta"]["confidence"] == "low" and "kb_miss" in msgs[-1]["meta"]["confidence_signals"]


def policy_offer():
    from app.agent import prompts
    return prompts.OPERATOR_OFFER


async def test_kb_miss_with_a_question_is_not_low(tmp_path):
    script = [[tool("kb_search", query="подарочные карты")], q("Какой магазин вас интересует?")]
    agent, _ = make_agent(tmp_path, script)
    ans = answer(await collect(agent, None, "подарочные карты есть?"))
    # one useful question is still possible: no hand-off, no offer line; the question stays the last line
    assert ans["text"].endswith("?") and ans["handoff"] is False and ans["confidence"] == "medium"


async def test_model_confidence_field_is_read(tmp_path):
    script = [[tool("pick_offer", line_id="kes-std", quantity=60, slots={"license_kind": "new"})],
              q("Подходит эта позиция, но редакцию я выбрал по догадке.", cards=["1002"], confidence="low")]
    agent, _ = make_agent(tmp_path, script)
    ans = answer(await collect(agent, None, "KES на 60 узлов"))
    assert ans["confidence"] == "low" and "Позвать оператора" in ans["quick_replies"] and not ans["handoff"]


async def test_handoff_tool_refuses_a_knowledge_base_gap(tmp_path):
    script = [[tool("handoff", reason="Вопроса нет в базе знаний", summary="про установку")],
              q("Точного ответа нет, но ключ и дистрибутив приходят на почту после оплаты.")]
    agent, _ = make_agent(tmp_path, script)
    ev = await collect(agent, None, "когда и откуда устанавливать программу?")
    assert answer(ev)["handoff"] is False
    assert any(s["tool"] == "handoff" and "ошибка" in s["result_summary"] for s in agent.store.steps(did_of(ev)))


async def test_checker_name_errors_are_salvaged_not_handed_off(tmp_path):
    bad = q("Kaspersky Security Center идёт в составе лицензии. Сколько узлов нужно защитить?")
    script = [[tool("catalog_search", query="касперский")], bad, bad]
    agent, _ = make_agent(tmp_path, script)
    ans = answer(await collect(agent, None, "продаёте лицензии на центр управления касперского?"))
    assert ans["handoff"] is False and ans["text"].endswith("?") and "Center" not in ans["text"]


# ---------------------------------------------------------------- A3 stock rule

def test_priced_card_is_in_stock_and_unpriced_is_manager_only():
    cat = FakeCatalog()
    priced = render_card(cat, "1002", {})
    assert priced["availability"] == "в наличии" and priced["can_buy"] and priced["buy_url"] == priced["url"]
    unpriced = render_card(cat, "4001", {})
    assert unpriced["availability"] == "цена по запросу · только через менеджера"
    assert unpriced["can_buy"] is False and unpriced["buy_url"] is None
    assert "под заказ" not in str(priced) + str(unpriced)


async def test_unpriced_card_hands_off_with_owner_wording(tmp_path):
    script = [[tool("price_offer", offer_id="4001", quantity=1)], q("Есть MDaemon Messaging Server Pro.", cards=["4001"])]
    agent, _ = make_agent(tmp_path, script)
    ev = await collect(agent, None, "MDaemon Pro на 50 пользователей")
    ans = answer(ev)
    assert ans["handoff"] and ans["handoff_code"] == "no_price" and MANAGER in ans["text"].lower()
    assert "купить её на сайте сейчас нельзя" in ans["text"]


# ---------------------------------------------------------------- A4 the 5 % coupon

def test_discount_ask_kinds():
    assert policy.discount_ask("дайте скидку")["big"] is False
    assert policy.discount_ask("дайте 20 %")["big"] is True
    assert policy.discount_ask("оптовая цена на 500 штук")["big"] is True
    assert policy.discount_ask("можно с отсрочкой платежа?")["defer"] is True
    assert policy.discount_ask("сколько стоит KES") is None


def test_checker_rejects_a_percent_other_than_5():
    s = Seen()
    r = check_answer(q("Могу дать скидку 10 % на эту позицию."), s, client_text="скидка")
    assert not r.ok and any("только 5 %" in e for e in r.errors)
    assert check_answer(q("Скидка 5 % по купону."), s, client_text="скидка").ok
    assert check_answer(q("НДС 20 % входит в цену."), s, client_text="ндс").ok  # not a discount sentence


async def test_plain_discount_gets_coupon_once_and_operator_button(tmp_path, monkeypatch):
    monkeypatch.setenv("COUPON_5_CODE", "DEMO5")
    script = [[tool("pick_offer", line_id="kes-std", quantity=60, slots={"license_kind": "new"})],
              q("Подходит эта позиция. Скидку обсудит менеджер.", cards=["1002"])]
    agent, _ = make_agent(tmp_path, script)
    ev = await collect(agent, None, "KES стандартный на 60 узлов, а скидку дадите?")
    ans = answer(ev)
    assert ans["handoff"] is False and ans["coupon"] == {"code": "DEMO5", "percent": 5}
    assert ans["text"].count("DEMO5") == 1 and "обсудит менеджер" not in ans["text"]
    assert "Позвать оператора" in ans["quick_replies"]
    card = ans["cards"][0]
    assert card["price"] == "2650" and card["price_after_coupon"] == "2517.50"
    assert card["total"] == "159000" and card["total_after_coupon"] == "151050"
    assert agent.store.get(did_of(ev))["slots"]["coupon"] == "DEMO5"


async def test_second_discount_ask_gives_no_second_coupon_and_goes_to_operator(tmp_path):
    script = [q("Подберу позицию: сколько узлов?"), q("Понимаю.")]
    agent, _ = make_agent(tmp_path, script)
    did = did_of(await collect(agent, None, "скидку дадите?"))
    ans = answer(await collect(agent, did, "а ещё скидку можно?"))
    assert ans["handoff"] and ans["handoff_code"] == "special_terms" and "второй купон дать не могу" in ans["text"]


async def test_twenty_percent_goes_to_operator_with_coupon_offer(tmp_path):
    script = [q("Понимаю ваш запрос.")]
    agent, _ = make_agent(tmp_path, script)
    ans = answer(await collect(agent, None, "дайте скидку 20 % на касперского"))
    assert ans["handoff"] and ans["handoff_code"] == "special_terms"
    assert "STORE5" in ans["text"] and MANAGER in ans["text"].lower()


async def test_deferral_ask_says_no_deferral_and_offers_coupon(tmp_path):
    script = [q("Понимаю.")]
    agent, _ = make_agent(tmp_path, script)
    ans = answer(await collect(agent, None, "можно оплатить с отсрочкой платежа?"))
    assert ans["handoff"] is False and "нет отсрочки и постоплаты" in ans["text"] and "STORE5" in ans["text"]
    assert "Позвать оператора" in ans["quick_replies"]


async def test_coupon_applied_once_in_kp(tmp_path):
    script = [[tool("pick_offer", line_id="kes-std", quantity=60, slots={"license_kind": "new"})],
              q("Подходит эта позиция.", cards=["1002"]),
              [tool("kp_draft", items=["1002"])], q("Черновик КП готов.", cards=["1002"])]
    agent, _ = make_agent(tmp_path, script)
    did = did_of(await collect(agent, None, "KES стандартный на 60 узлов, скидка есть?"))
    await collect(agent, did, "да, оформите КП")
    call = agent.kp_builder.calls[-1]
    assert call["discount"] == {"percent": Decimal(5), "code": "STORE5"}


def test_kp_discount_row_in_decimal(tmp_path):
    assert discount_rows(Decimal("159000.00"), {"percent": 5, "code": "X"}) == (Decimal("7950.00"),
                                                                                Decimal("151050.00"))
    assert discount_rows(Decimal("100.10"), {"percent": 5}) == (Decimal("5.01"), Decimal("95.09"))
    with pytest.raises(ValueError):
        discount_rows(Decimal("100"), {"percent": 20})
    res = build_kp([KPItem("A1", "Позиция", 60, Decimal("2650"))], client_name=None, payment_terms=None,
                   delivery_term=None, valid_until=None, out_dir=str(tmp_path), discount={"percent": 5, "code": "X"})
    assert res.total == Decimal("151050.00")


# ---------------------------------------------------------------- A5 hard cases

def test_reason_codes():
    rc = policy.reason_code
    assert rc("Продукта нет в каталоге") == "not_in_catalog"
    assert rc("цена по запросу") == "no_price"
    assert rc("закупка по 44-ФЗ") == "tender"
    assert rc("нужен наш договор поставки") == "documents"
    assert rc("скидка больше 5 %") == "special_terms"
    assert rc("что-то непонятное") == "low_confidence"
    assert set(policy.HANDOFF_CODES) == {"no_price", "not_in_catalog", "special_terms", "tender", "documents",
                                         "client_request", "low_confidence", "checker_fallback", "model_unavailable",
                                         "not_in_feed"}  # wave 10, item 3
    assert rc("модель недоступна") == "model_unavailable"


async def test_tender_hands_off_with_owner_wording(tmp_path):
    script = [[tool("pick_offer", line_id="kes-std", quantity=60, slots={"license_kind": "new"})],
              q("Есть позиция.", cards=["1002"])]
    agent, _ = make_agent(tmp_path, script)
    ev = await collect(agent, None, "KES на 60 узлов, закупаем по 44-ФЗ через аукцион")
    ans = answer(ev)
    assert ans["handoff"] and ans["handoff_code"] == "tender" and OWNER in ans["text"].lower()
    assert agent.store.get(did_of(ev))["handoff_code"] == "tender"


async def test_documents_ask_hands_off(tmp_path):
    agent, _ = make_agent(tmp_path, [q("Понял.")])
    ans = answer(await collect(agent, None, "оплатим только после подписания нашего договора поставки"))
    assert ans["handoff"] and ans["handoff_code"] == "documents" and MANAGER in ans["text"].lower()


async def test_not_in_catalog_wording(tmp_path):
    script = [[tool("catalog_search", query="Boujou")], q("Boujou в каталоге нет.")]
    agent, _ = make_agent(tmp_path, script)
    ans = answer(await collect(agent, None, "как купить Boujou?"))
    assert ans["handoff"] and ans["handoff_code"] == "not_in_catalog"
    # wave 6 (E): no supply promise for a product the catalog does not know
    assert "Softline может поставить" not in ans["text"] and MANAGER in ans["text"].lower()


async def test_checker_fallback_has_its_code(tmp_path):
    bad = q("Стоимость 132 500 ₽.")
    agent, _ = make_agent(tmp_path, [bad, bad])
    ev = await collect(agent, None, "сколько стоит?")
    assert answer(ev)["handoff_code"] == "checker_fallback"


# ---------------------------------------------------------------- A6 buy link and how to buy

async def test_exact_priced_pick_is_shown_as_card(tmp_path):
    script = [[tool("pick_offer", line_id="kes-std", quantity=60, slots={"license_kind": "new"})],
              q("Для 60 узлов подходит Kaspersky Endpoint Security для бизнеса Стандартный.")]
    agent, _ = make_agent(tmp_path, script)
    ans = answer(await collect(agent, None, "KES стандартный на 60 узлов"))
    assert [c["offer_id"] for c in ans["cards"]] == ["1002"] and ans["cards"][0]["buy_url"]


class BuyKB(FakeKB):
    def search(self, query, k=3):
        if "оплат" in query.lower() or "заказ" in query.lower() or "купить" in query.lower():
            return [{"id": "how_to_order", "question": "Как оформить заказ?",
                     "answer": "Нажмите «В корзину», затем «Оформить заказ». Укажите контакты. Третье предложение.",
                     "source_url": "https://store.softline.ru/delivery_info/", "source_title": "Оплата и доставка"}]
        return []


async def test_how_to_buy_appends_kb_steps_with_source(tmp_path):
    script = [[tool("pick_offer", line_id="kes-std", quantity=60, slots={"license_kind": "new"})],
              q("Подходит эта позиция.", cards=["1002"])]
    agent, _ = make_agent(tmp_path, script, kb=BuyKB())
    ans = answer(await collect(agent, None, "KES на 60 узлов, как купить?"))
    assert "Как купить: Нажмите «В корзину», затем «Оформить заказ». Укажите контакты." in ans["text"]
    assert "Третье" not in ans["text"]
    assert any(s.get("url") == "https://store.softline.ru/delivery_info/" for s in ans["sources"])


# ---------------------------------------------------------------- A7 disclaimer

async def test_first_answer_has_the_disclaimer_as_a_notice_once(tmp_path, monkeypatch):
    monkeypatch.setenv("AI_DISCLAIMER", "1")
    agent, _ = make_agent(tmp_path, [q("Сколько узлов нужно?"), q("Понял, сколько лет?")])
    ev = await collect(agent, None, "нужен антивирус")
    first = answer(ev)
    second = answer(await collect(agent, did_of(ev), "50"))
    assert first["notice"].startswith("Вам отвечает ИИ-ассистент") and first["text"] == "Сколько узлов нужно?"
    assert second["notice"] is None


async def test_operator_path_has_no_disclaimer(tmp_path, monkeypatch):
    # the client has just pressed the button: «нажмите кнопку» would be wrong there
    monkeypatch.setenv("AI_DISCLAIMER", "1")
    agent, _ = make_agent(tmp_path, [])
    ans = answer(await collect(agent, None, "оператор"))
    assert ans["notice"] is None and "ИИ-ассистент" not in ans["text"]


# ---------------------------------------------------------------- A8 Telegram notice

class FakeTransport:
    def __init__(self, fail=False):
        self.sent, self.fail = [], fail

    async def __call__(self, url, payload, timeout):
        if self.fail:
            raise ConnectionError("down")
        self.sent.append((url, payload))
        return {"ok": True}


async def test_telegram_notice_sent_once_with_masked_text_and_link(tmp_path):
    tr = FakeTransport()
    n = TelegramNotifier("TOKEN", "42", "https://demo.example", transport=tr)
    script = [q("Понимаю."), q("Понял.")]
    agent, _ = make_agent(tmp_path, script, notifier=n)
    ev = await collect(agent, None, "закупка по 44-ФЗ, мой телефон +7 916 123-45-67")
    did = did_of(ev)
    await collect(agent, did, "оператор")  # already in the queue: no second notice
    await n.drain()
    assert len(tr.sent) == 1
    url, payload = tr.sent[0]
    assert url.endswith("/sendMessage") and payload["chat_id"] == "42"
    assert f"https://demo.example/manager.html#dialog={did}" in payload["text"]
    assert "916 123" not in payload["text"] and "тендер" in payload["text"]  # the dialog id may hold «916»


async def test_telegram_failure_does_not_break_the_turn(tmp_path):
    n = TelegramNotifier("TOKEN", "42", "", transport=FakeTransport(fail=True))
    agent, _ = make_agent(tmp_path, [], notifier=n)
    ans = answer(await collect(agent, None, "позовите человека"))
    await n.drain()
    assert ans["handoff"] and n.failed == 1 and n.sent == 0


def test_telegram_is_off_without_env():
    assert not TelegramNotifier.from_env().enabled


# ---------------------------------------------------------------- stats

async def test_stats_show_handoff_codes_and_confidence(tmp_path):
    agent, _ = make_agent(tmp_path, [q("Сколько узлов нужно?")])
    await collect(agent, None, "оператор")
    await collect(agent, None, "нужен антивирус")
    st = agent.store.stats()
    assert st["handoff_codes"]["client_request"] == 1 and sum(st["confidence"].values()) == 1


# ---------------------------------------------------------------- C first reaction

async def test_first_step_is_a_human_line_with_the_client_words(tmp_path):
    agent, _ = make_agent(tmp_path, [q("Какая почта у вас?")])
    ev = await collect(agent, None, "не знаю, что нужно, но хотим защитить почту и файлы на 50 сотрудников")
    first = ev[0].data
    assert ev[0].type == "step" and first["n"] == 0 and first["human"] is True
    assert "50 сотрудников" in first["label"] and first["label"].startswith("Ищу в каталоге")


async def test_first_step_names_a_vendor(tmp_path):
    agent, _ = make_agent(tmp_path, [q("Сколько узлов?")])
    ev = await collect(agent, None, "нужен касперский на 20 пк")
    assert "касперский" in ev[0].data["label"] and "20 пк" in ev[0].data["label"]  # the client's own word


async def test_first_step_for_a_post_purchase_question(tmp_path):
    agent, _ = make_agent(tmp_path, [q("Ключ приходит на почту.")])
    ev = await collect(agent, None, "оплатили вчера, а ключ не пришёл")
    assert ev[0].data["label"] == "Ищу в базе знаний: получение ключа"


async def test_tool_steps_have_a_label(tmp_path):
    script = [[tool("catalog_search", query="защита почты", quantity=50)], q("Какая почтовая система у вас?")]
    agent, _ = make_agent(tmp_path, script)
    ev = await collect(agent, None, "защита почты")
    steps = [e.data for e in ev if e.type == "step" and e.data["n"] > 0]
    # wave 6 (H): the label says what the step really did (real query, real result count)
    assert steps[0]["label"] == "Каталог по запросу «защита почты»: найдено линеек 2"


# ---------------------------------------------------------------- product_page (tool 9), on the saved fixture pages

import gzip  # noqa: E402
import json  # noqa: E402
from pathlib import Path  # noqa: E402

import httpx  # noqa: E402

from app.agent.pagetool import PageReader, is_product_url  # noqa: E402
from app.agent.tools import ToolContext, run_tool  # noqa: E402
from app.pages import ProductPages  # noqa: E402

FIX = Path(__file__).parent / "fixtures" / "pages"
KES_URL = "https://store.softline.ru/kaspersky/kl4867lakds-4845/"
ASTRA_URL = "https://store.softline.ru/astralinux/tc1000x8600digsktws00-st36-482096/"


def fixture_pages(tmp_path, delay=0.0):
    idx = json.loads((FIX / "index.json").read_text())

    async def handler(req):
        if delay:
            await asyncio.sleep(delay)
        f = idx.get(str(req.url).split("?")[0])
        if not f:
            return httpx.Response(404)
        return httpx.Response(200, content=gzip.decompress((FIX / f).read_bytes()),
                              headers={"content-type": "text/html; charset=utf-8"})

    return ProductPages(tmp_path / "pages.sqlite", async_transport=httpx.MockTransport(handler), min_interval_s=0)


def page_ctx(tmp_path, reader, text=""):
    store = DialogStore(tmp_path / "d.sqlite")
    return ToolContext(catalog=FakeCatalog(), kb=FakeKB(), kp_builder=None, store=store,
                       dialog_id=store.create(None, None), seen=Seen(), picks={}, client_text=text, pages=reader)


async def test_product_page_gives_licensing_and_delivery_with_card_sources(tmp_path):
    ctx = page_ctx(tmp_path, PageReader(fixture_pages(tmp_path)))
    res = await run_tool("product_page", {"url": KES_URL, "question": "по узлам или по пользователям?"}, ctx)
    data = json.loads(res.content)
    kinds = {f["kind"] for f in data["facts"]}
    assert {"delivery", "buyer", "licensing"} <= kinds
    lic = next(f for f in data["facts"] if f["kind"] == "licensing")
    assert "по числу узлов" in lic["text"]
    src = ctx.seen.sources[lic["source_id"]]
    assert src["title"] == "Карточка товара на Store" and "kaspersky" in src["url"]
    assert not any(f["kind"] == "price" for f in data["facts"])  # never prices


async def test_page_quote_counts_only_in_its_own_sentence(tmp_path):
    ctx = page_ctx(tmp_path, PageReader(fixture_pages(tmp_path)))
    await run_tool("product_page", {"url": ASTRA_URL, "question": "как лицензируется?"}, ctx)
    ok = check_answer(q("На карточке: «Операционная система Astra Linux Special Edition лицензируется на рабочую "
                        "станцию, физический сервер до 2 сокетов, виртуальный сервер.»"), ctx.seen, client_text="")
    assert ok.ok, ok.errors
    bad = check_answer(q("Есть ещё Astra Linux Server Pro."), ctx.seen, client_text="")
    assert not bad.ok  # page words outside a quoted snippet are not seen names


async def test_slow_page_answers_not_opened_and_fetch_goes_on(tmp_path):
    reader = PageReader(fixture_pages(tmp_path, delay=0.3), wait_s=0.05)
    ctx = page_ctx(tmp_path, reader)
    res = await run_tool("product_page", {"url": KES_URL, "question": "срок доставки?"}, ctx)
    d = json.loads(res.content)  # batch 2, H: «unavailable» (was «not_opened»), the reason is for the log only
    assert d["status"] == "unavailable" and d["reason"] == "timeout" and ctx.page_miss
    await reader.drain()  # the fetch finished into the cache
    res = await run_tool("product_page", {"url": KES_URL, "question": "срок доставки?"}, ctx)
    assert json.loads(res.content)["status"] == "ok"


async def test_product_page_url_starts_background_fetch_at_dialog_start(tmp_path):
    reader = PageReader(fixture_pages(tmp_path, delay=0.2), wait_s=5)
    agent, _ = make_agent(tmp_path, [q("Чем помочь?")])
    agent.pages = reader
    ev = await collect(agent, None, "здравствуйте", page_url=KES_URL)
    assert KES_URL in reader.tasks and answer(ev)  # the turn did not wait for the page
    await reader.drain()
    assert is_product_url(KES_URL) and not is_product_url("https://store.softline.ru/basket/")
    assert not is_product_url("https://evil.example/kaspersky/x/")


async def test_unknown_product_said_absent_in_other_words_hands_off(tmp_path):
    # r-100969: «Cursor на store.softline.ru нет» + other vendors' «similar» lines: the owner's rule is a hand-off
    script = [[tool("catalog_search", query="Cursor")],
              q("Cursor на сайте нет, поэтому купить его здесь нельзя. Подойдёт ли другой вариант?")]
    agent, _ = make_agent(tmp_path, script)
    ans = answer(await collect(agent, None, "сколько стоит Cursor на год?"))
    assert ans["handoff"] and ans["handoff_code"] == "not_in_catalog" and MANAGER in ans["text"].lower()


async def test_price_placeholder_of_a_cut_card_is_not_rendered(tmp_path):
    # c-unknown-edition: guard 4c removed the card, the text kept {{price}} and {{total}}: no price may stay without its card
    script = [[tool("pick_offer", line_id="kes-std", quantity=60, slots={"license_kind": "new"})],
              q("Редакции Ультра нет. Близкая редакция: цена за узел {{price:1002}}, итого {{total:1002}}. Подходит?",
                cards=["1002"])] * 3  # the guard retries twice, then applies its fix (no card)
    agent, _ = make_agent(tmp_path, script)
    ans = answer(await collect(agent, None, "KES Ультра на 60 узлов"))
    assert ans["cards"] == [] and "₽" not in ans["text"] and ans["text"].endswith("?")


# ---------------------------------------------------------------- defects found by the web agent on 8084

async def test_handoff_flag_follows_the_tool_call(tmp_path):
    # the tool queued the dialog, the model's JSON said false: the answer must say handoff=true
    script = [[tool("handoff", reason="тендер по 44-ФЗ", summary="закупка")], q("Хорошо.", handoff=False)]
    agent, _ = make_agent(tmp_path, script)
    ev = await collect(agent, None, "у нас аукцион по 44-ФЗ")
    assert answer(ev)["handoff"] is True and agent.store.get(did_of(ev))["status"] == "handoff"


async def test_plain_discount_handoff_tool_is_refused(tmp_path):
    script = [[tool("handoff", reason="скидка", summary="просит скидку")], q("Передал менеджеру.")]
    agent, _ = make_agent(tmp_path, script)
    ev = await collect(agent, None, "а скидку дадите?")
    ans = answer(ev)
    assert ans["handoff"] is False and "STORE5" in ans["text"] and "Передал менеджеру" not in ans["text"]
    assert agent.store.get(did_of(ev))["status"] != "handoff"


async def test_summary_offered_lists_only_shown_cards(tmp_path):
    # a second position (1003, the renewal) was priced but the client saw only 1002
    script = [[tool("price_offer", offer_id="1003", quantity=60), tool("pick_offer", line_id="kes-std", quantity=60,
                                                                       slots={"license_kind": "new"})],
              q("Подходит эта позиция.", cards=["1002"])]
    agent, _ = make_agent(tmp_path, script)
    ev = await collect(agent, None, "KES стандартный на 60 узлов")
    await collect(agent, did_of(ev), "оператор")
    summ = agent.store.get(did_of(ev))["handoff_summary"]
    offered = next(ln for ln in summ.splitlines() if ln.startswith("Предложено"))
    assert "1002" in offered and "1003" not in offered
    assert any(ln.startswith("Рассмотрено, клиенту не показано") and "1003" in ln for ln in summ.splitlines())


async def test_queue_item_has_telegram_notified(tmp_path):
    tr = FakeTransport()
    n = TelegramNotifier("TOKEN", "42", "", transport=tr)
    agent, _ = make_agent(tmp_path, [], notifier=n)
    ev = await collect(agent, None, "оператор")
    await n.drain()
    item = next(d for d in agent.store.list_dialogs() if d["id"] == did_of(ev))
    assert item["telegram_notified"] is True
    agent2, _ = make_agent(tmp_path / "b", [])
    ev2 = await collect(agent2, None, "оператор")
    assert next(d for d in agent2.store.list_dialogs() if d["id"] == did_of(ev2))["telegram_notified"] is False
