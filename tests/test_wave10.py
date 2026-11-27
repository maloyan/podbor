"""Wave 10: the replay triage of 2026-11-27 (495 real requests, research/REPLAY_TRIAGE_2026-11-27.md).

Client texts here are paraphrases, never real client chats. Product names, articles and URLs are real feed data.
Tests that need the real catalog skip when var/catalog.sqlite is absent.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

DB = Path(__file__).resolve().parent.parent / "var" / "catalog.sqlite"
real = pytest.mark.skipif(not DB.exists(), reason="needs var/catalog.sqlite")


@pytest.fixture(scope="module")
def cat():
    from app.catalog.store import Catalog
    return Catalog(str(DB))


# ---------------------------------------------------------------- 1. a noisy product phrase

# (noisy phrase in the client's own word order, a word the top line title must hold)
NOISY = [
    ("я хотел пока только месяц microsoft 365 персональный", "365"),
    ("будет достаточно приобрести криптопро csp", "csp"),
    ("у нас использование xspider", "xspider"),
    ("субд cronos lx", "cronos"),
    ("хотела vdi revit для работы пк ноутбуке для учебы", "revit"),
    ("медиа пак kaspersky endpoint security 12 для windows", "endpoint"),
    ("получить антивирус касперского связи с переходом", "kaspersky"),
    ("организацию для теста одну серверную astra linux", "astra"),
    ("консультация по выбору конкретной поставку kaspersky total security", "total"),
    ("годовое пользование dr.web security space на компьютер", "space"),
]


@real
@pytest.mark.parametrize("phrase,word", NOISY)
def test_noisy_phrase_finds_the_named_line(cat, phrase, word):
    hits = cat.search_lines(phrase, limit=5)
    assert hits, phrase
    assert any(word in (h.title + " " + h.vendor).lower() for h in hits[:3]), [h.title for h in hits[:3]]


@real
@pytest.mark.parametrize("phrase", ["хотели зохо", "хотела бы узнать подробнее", "сколько будет стоить для нас"])
def test_filler_words_never_match_junk(cat, phrase):
    # «хотела» must not match a hotel module by transliteration
    hits = cat.search_lines(phrase, limit=3)
    assert not any("hotel" in h.title.lower() for h in hits), [h.title for h in hits]


# ---------------------------------------------------------------- 1 + 10b. the client's phrase is never echoed raw

def test_product_query_drops_html_tags():
    from app.agent import prefetch as pf
    q = pf.product_query("<script>alert(1)</script> Нужен Kaspersky Endpoint Security на 10 ПК <img src=x onerror=a()>",
                         None)
    assert q and "<" not in q and "script" not in q.lower() and "img" not in q.lower()
    assert "Kaspersky Endpoint Security" in q


@pytest.mark.parametrize("raw,want", [
    ("<b>Zorblax</b> Antivirus <img src=x onerror=alert(1)>", "Zorblax Antivirus"),
    ("я хотел пока только месяц microsoft 365 персональный", "microsoft 365 персональный"),
    ("Zorblax\" onmouseover=\"x", "Zorblax onmouseover x"),
])
def test_safe_product_name(raw, want):
    from app.agent import prefetch as pf
    assert pf.safe_product_name(raw) == want


@pytest.mark.parametrize("raw", ["", "   ", "<<>>", "как бы мне узнать сколько это всё будет стоить для нашей компании",
                                 "a" * 80])
def test_safe_product_name_gives_none_for_no_product_or_long_text(raw):
    from app.agent import prefetch as pf
    assert pf.safe_product_name(raw) is None


# ---------------------------------------------------------------- 5. the sentence splitter

SPLIT_TEXTS = [
    "Позиции «Пример Про» в каталоге Store.softline.ru сейчас нет. Могу предложить близкий продукт.",
    "НДС не облагается (пп. 26 п. 2 ст. 149 НК РФ). Цена в карточке конечная.",
    "1. Вопрос по лицензии: срок действия\n2. Второй вопрос по ключу",
    "Есть версии 5.0 и 4.0. Какая нужна?",
    "Подробнее на docs.softline.com/ru-ru/lk/trial-license. Там описан порядок.",
    "Варианты: 1. Kaspersky Endpoint Security 2. Dr.Web Desktop Security Suite. Какой ближе?",
    "Цена 3 700,50 руб. за лицензию, т.е. за одно рабочее место. Срок поставки 1 день.",
    "Артикул KL4863RAQFS.0 есть в каталоге. Цена в карточке ниже.",
]


@pytest.mark.parametrize("text", SPLIT_TEXTS)
def test_sentence_split_join_gives_the_text(text):
    from app.agent.checker import SENT_RE
    parts = [m.group(0) for m in SENT_RE.finditer(text)]
    assert "".join(parts) == text.replace("\n", "")
    for p in parts:
        s = p.strip()
        assert not s or not re.match(r"(?:softline|ru|com)\b", s), (s, parts)  # no domain tail starts a fragment
        assert not re.match(r"\d+\s+[А-ЯA-Z]", s) or s.startswith(("1.", "2.")), (s, parts)  # no «1 Вопрос»


def test_sentence_split_keeps_whole_sentences():
    from app.agent.checker import SENT_RE
    parts = [m.group(0).strip() for m in SENT_RE.finditer(SPLIT_TEXTS[0])]
    assert parts == ["Позиции «Пример Про» в каталоге Store.softline.ru сейчас нет.", "Могу предложить близкий продукт."]
    parts = [m.group(0).strip() for m in SENT_RE.finditer(SPLIT_TEXTS[1])]
    assert parts == ["НДС не облагается (пп. 26 п. 2 ст. 149 НК РФ).", "Цена в карточке конечная."]
    parts = [m.group(0).strip() for m in SENT_RE.finditer(SPLIT_TEXTS[2])]
    assert parts == ["1. Вопрос по лицензии: срок действия", "2. Второй вопрос по ключу"]


def test_compose_split_knows_legal_abbreviations():
    from app.agent import compose
    assert [s.text for s in compose.split(SPLIT_TEXTS[1])] == ["НДС не облагается (пп. 26 п. 2 ст. 149 НК РФ).",
                                                               "Цена в карточке конечная."]
    assert [s.text for s in compose.split(SPLIT_TEXTS[0])][0].endswith("сейчас нет.")


# ---------------------------------------------------------------- 4. a year in the page URL is no offer id

SHOP = "https://store.softline.ru"
YEAR_URLS = [
    "/microsoft/microsoft-office-dlya-doma-i-biznesa-2024/",
    "/microsoft/microsoft-office-dlya-doma-i-ucheby-2024/",
    "/microsoft/microsoft-office-dlya-doma-2024/",
    "/microsoft/microsoft-office-professionalnyy-2021/",
    "/microsoft/windows-server-standard-2022/",
    "/microsoft/windows-server-standard-2019/",
    "/microsoft/microsoft-project-standard-2024/",
    "/microsoft/microsoft-visio-standard-2024/",
    "/microsoft/microsoft-office-standard-2016/",
    "/microsoft/microsoft-office-dlya-doma-i-biznesa-2021/",
]
OFFER_URLS = [("/anydesk/-402265/", "402265"), ("/anydesk/-402267/", "402267"), ("/artechscan/-129471/", "129471"),
              ("/ascon/ascon-0049974-384333/", "384333"), ("/astralinux/os2001x8618digsktsr01-so12-487944/", "487944"),
              ("/astralinux/os2101x8618dig000ws01-so12-488124/", "488124"), ("/basealt/alt10-t0535-12-486682/", "486682"),
              ("/basealt/alt11-0300w-494496/", "494496"), ("/corel/esdcdgssub1yrow-415981/", "415981"),
              ("/digt/-421003/", "421003")]


@real
@pytest.mark.parametrize("path", YEAR_URLS)
def test_year_in_url_is_not_an_offer_id(cat, path):
    hit = cat.lookup([SHOP + path])[0]
    for o in hit.offers:
        assert o.url.rstrip("/").lower() == (SHOP + path).rstrip("/").lower() or "sql server" not in o.name.lower(), \
            (path, o.id, o.name)
    assert not any("SQL Server Enterprise Edition 2017" in o.name for o in hit.offers), path


@real
@pytest.mark.parametrize("path,oid", OFFER_URLS)
def test_offer_id_in_url_still_resolves(cat, path, oid):
    hit = cat.lookup([SHOP + path])[0]
    assert hit.status == "found" and [o.id for o in hit.offers][:1] == [oid]


@real
def test_office_2024_family_page_resolves_to_its_line(cat):
    hit = cat.lookup([SHOP + "/microsoft/microsoft-office-dlya-doma-i-biznesa-2024/"])[0]
    titles = [h.title for h in hit.lines] + [o.name for o in hit.offers]
    assert any("для дома и бизнеса 2024" in t for t in titles), titles


# ---------------------------------------------------------------- 2. the turn budget plan

import asyncio  # noqa: E402

from tests.fakes import FakeCatalog, FakeKB, FakeKP, ScriptedLLM, tool  # noqa: E402


class ToolsLLM(ScriptedLLM):
    """Records whether each call offered tools; optional sleep per call index."""

    def __init__(self, script, sleeps=None):
        super().__init__(script)
        self.tools_seen: list[bool] = []
        self.sleeps = sleeps or {}

    async def chat(self, messages, tools=None, tool_choice=None, **kw):
        self.tools_seen.append(tools is not None)
        d = self.sleeps.get(len(self.tools_seen))
        if d:
            await asyncio.sleep(d)
        return await super().chat(messages, tools, tool_choice, **kw)


def _agent(tmp_path, llm, **kw):
    from app.agent.loop import Agent
    from app.agent.memory import DialogStore
    from app.agent.notify import TelegramNotifier
    return Agent(llm=llm, catalog=FakeCatalog(), kb=FakeKB(), kp_builder=FakeKP(tmp_path / "kp"),
                 store=DialogStore(tmp_path / "d.sqlite"), log_dir=tmp_path / "logs",
                 notifier=TelegramNotifier(None, None), **kw)


async def _run(agent, msg, did=None):
    return [e async for e in agent.run_turn(did, msg, None)]


def _ans(ev):
    return next(e.data for e in ev if e.type == "answer")


def _done(ev):
    return next(e.data for e in ev if e.type == "done")


async def test_after_five_tool_calls_the_next_call_is_final(tmp_path):
    three = [tool("catalog_search", query="касперский")] * 3
    llm = ToolsLLM([three, three, {"text": "Какой срок нужен?", "cards": [], "quick_replies": [], "sources": []},
                    {"text": "x", "cards": [], "quick_replies": [], "sources": []}])
    ev = await _run(_agent(tmp_path, llm), "касперский")
    assert llm.tools_seen[:3] == [True, True, False]  # 6 tool calls after two rounds: the third call has no tools
    assert _ans(ev)["text"]


async def test_soft_deadline_with_an_exact_pick_answers_by_code(tmp_path, monkeypatch):
    monkeypatch.setenv("TURN_SOFT_S", "0.3")
    llm = ToolsLLM([[tool("price_offer", offer_id="1002", quantity=60)],
                    {"text": "никогда", "cards": [], "quick_replies": [], "sources": []}], sleeps={1: 0.4})
    ev = await _run(_agent(tmp_path, llm, turn_deadline=10.0), "KES 60")
    a = _ans(ev)
    assert len(llm.tools_seen) == 1  # no second model call after the soft limit
    assert [c["offer_id"] for c in a["cards"]] == ["1002"]
    assert _done(ev)["path"] == "deadline_code"
    assert "оператор даст" not in a["text"].lower()


class HangLLM(ScriptedLLM):
    async def chat(self, messages, tools=None, tool_choice=None, **kw):
        if self.seen:
            await asyncio.sleep(3)
        return await super().chat(messages, tools, tool_choice, **kw)


async def test_hard_deadline_after_model_work_answers_by_code(tmp_path):
    llm = HangLLM([[tool("price_offer", offer_id="1002", quantity=60)], {"text": "x"}])
    ev = await _run(_agent(tmp_path, llm, turn_deadline=0.9, call_timeout=0.45), "KES 60")
    a = _ans(ev)
    assert [c["offer_id"] for c in a["cards"]] == ["1002"]
    assert _done(ev)["path"] == "deadline_code"


# ---------------------------------------------------------------- 3. a shop product page the feed does not hold

GAP_URL = "https://store.softline.ru/aquarius/monoblok-aquarius-mnb-pro-t904-777001/"


@pytest.fixture
def fast(monkeypatch):
    monkeypatch.setenv("PREFETCH", "1")
    monkeypatch.setenv("FAST_PATHS", "1")


async def test_page_offer_not_in_feed_hands_off_by_code(tmp_path, fast):
    llm = ToolsLLM([])
    agent = _agent(tmp_path, llm)
    ev = [e async for e in agent.run_turn(None, "Подскажите стоимость и наличие", GAP_URL)]
    a = _ans(ev)
    assert not llm.tools_seen  # no model call
    assert a["handoff"] and a["handoff_code"] == "not_in_feed"
    assert "нет в прайс-фиде" in a["text"] and "какой продукт" not in a["text"].lower()
    assert _done(ev)["path"] == "fast_not_in_feed"
    summ = agent.store.get(_done(ev)["dialog_id"])["handoff_summary"] or ""
    assert "aquarius" in summ.lower()


async def test_page_not_in_feed_but_client_names_a_catalog_product_goes_on(tmp_path, fast):
    llm = ToolsLLM([{"text": "Какой срок нужен?", "cards": [], "quick_replies": [], "sources": []}] * 3)
    agent = _agent(tmp_path, llm)
    ev = [e async for e in agent.run_turn(None, "А сколько стоит Kaspersky Endpoint Security на 60 ПК?", GAP_URL)]
    assert _done(ev)["path"] != "fast_not_in_feed"


def test_not_in_feed_is_a_known_code():
    from app.agent import policy, prompts
    assert "not_in_feed" in policy.HANDOFF_CODES and policy.HANDOFF_LABELS["not_in_feed"] == "нет в фиде"
    assert prompts.HANDOFF_TEXTS["not_in_feed"]


@pytest.mark.parametrize("url,oid", [(GAP_URL, "777001"), ("https://store.softline.ru/inferit/-523344/", "523344"),
                                     ("https://store.softline.ru/microsoft/microsoft-office-dlya-doma-2024/", None),
                                     ("https://store.softline.ru/kaspersky/", None)])
def test_page_offer_id(url, oid):
    from app.agent.prefetch import page_offer_id
    assert page_offer_id(url) == oid


# ---------------------------------------------------------------- H. a product page that does not open

class _DeadPages:
    """A page reader whose pages never open (the store is down)."""
    tasks: dict = {}

    async def get(self, url):
        return None, False

    def reason(self, url):
        return "fetch_failed"


async def test_unavailable_page_never_tells_the_client_about_a_failure():
    import json as _json

    from app.agent import tools as T
    from app.agent.checker import Seen
    ctx = T.ToolContext(catalog=FakeCatalog(), kb=FakeKB(), kp_builder=None, store=None, dialog_id="d", seen=Seen(),
                        picks={}, client_text="кому можно купить?", dialog_slots={}, pages=_DeadPages())
    res = await T.run_tool("product_page", {"url": "https://store.softline.ru/kaspersky/kes/", "question": "кому"}, ctx)
    d = _json.loads(res.content)
    assert d["status"] == "unavailable" and d["available"] is False and d["reason"] == "fetch_failed"
    assert "не говори клиенту о сбое" in d["hint"] and "не открылась" not in d["hint"]


@pytest.mark.parametrize("text", [
    "Карточку товара сейчас открыть не удалось. Лицензию покупают юрлица. Подробнее по ссылке.",
    "К сожалению, карточка товара не открылась, поэтому отвечу по каталогу. Лицензию покупают юрлица.",
])
def test_card_failure_sentences_are_cut(text):
    from app.agent.checker import drop_card_failure
    out = drop_card_failure(text)
    assert "не открыл" not in out and "не удалось" not in out and "Лицензию покупают юрлица." in out


# ---------------------------------------------------------------- C. an organisation never gets a home edition

def _q(text, **kw):
    return {"text": text, "cards": [], "quick_replies": [], "sources": [], "handoff": False, **kw}


@pytest.mark.parametrize("text,qty,org", [
    ("Нужен офис для библиотеки", None, True), ("ООО Ромашка, ИНН [инн], нужен Office", None, True),
    ("нужен Office на 54 компьютера", 54, True), ("для организации", None, True), ("для юрлица", None, True),
    ("Нужен офис для себя на домашний ПК", 1, False), ("нужен офис", 1, False),
])
def test_org_signal(text, qty, org):
    from app.agent.loop import org_signal
    assert org_signal(text, qty) is org


async def test_home_card_is_dropped_for_an_organisation(tmp_path, monkeypatch):
    from tests import fakes
    monkeypatch.setitem(fakes.OFFERS, "9001", fakes._offer("9001", "office-home", "Microsoft Office для дома 2024, 1 ПК",
                                                           "EP2-06606", "9990", (1, 999), term=0))
    monkeypatch.setitem(fakes.OFFERS, "9002", fakes._offer("9002", "office-hb", "Microsoft Office для дома и бизнеса 2024",
                                                           "EP2-06607", "36584", (1, 999), term=0))
    llm = ScriptedLLM([[tool("price_offer", offer_id="9001", quantity=54), tool("price_offer", offer_id="9002", quantity=54)],
                       _q("Два варианта: {{name:9002}} и {{name:9001}}.", cards=["9002", "9001"])])
    ev = await _run(_agent(tmp_path, llm), "Нужен Microsoft Office для библиотеки, 54 места")
    a = _ans(ev)
    ids = [c["offer_id"] for c in a["cards"]]
    assert "9001" not in ids and "9002" in ids
    assert "для дома 2024" not in a["text"].replace("для дома и бизнеса 2024", "")


# ---------------------------------------------------------------- D. text defects the client sees

@pytest.mark.parametrize("raw,want_in,want_out", [
    ("КП оформлю на [компания], ИНН [инн]. Позиции в карточках ниже.", "ваша компания", "["),
    ("Реквизиты «[компания]» сохранил.", "ваша компания", "["),
    ("Напишу на [email], как будет готово. Цена в карточке.", "Цена в карточке.", "["),
    ("Ваш паспорт [паспорт] не нужен. Цена в карточке.", "Цена в карточке.", "["),
])
def test_mask_tokens_never_reach_the_client(raw, want_in, want_out):
    from app.agent.compose import unmask
    out = unmask(raw)
    assert want_in in out and want_out not in out


def test_he_will_contact_gets_a_subject():
    from app.agent.compose import fix_orphan_subject
    assert fix_orphan_subject("Он свяжется с вами сегодня.").startswith("Менеджер свяжется")
    assert fix_orphan_subject("Передал менеджеру. Он свяжется с вами.") == "Передал менеджеру. Он свяжется с вами."


def test_card_reference_with_no_card_is_cut():
    from app.agent.compose import drop_card_ref
    assert drop_card_ref("Цена 100 руб. Подробности см. карточку.", has_cards=False) == "Цена 100 руб."
    assert "карточк" in drop_card_ref("Подробности в карточке ниже.", has_cards=True)


def test_vat_kb_text_is_split_in_whole_sentences():
    from app.agent.checker import SENT_RE
    t = "Программы для ЭВМ не облагаются НДС (пп. 26 п. 2 ст. 149 НК РФ). Цена в каталоге конечная."
    parts = [m.group(0).strip() for m in SENT_RE.finditer(t)]
    assert parts[0].endswith("НК РФ).") and not any(p.startswith(("(пп)", "26 п", "2 ст")) for p in parts)


@pytest.mark.parametrize("msg,named", [("как долго счёт будете выставлять?", False), ("когда придёт ключ?", False),
                                       ("Нужен Zorblax Antivirus", True), ("KL4863RAQFS", True),
                                       ("есть ли у вас касперский?", True)])
def test_product_named(msg, named):
    from app.agent.loop import product_named
    assert product_named(msg) is named


# ---------------------------------------------------------------- G. dates in Moscow time

def test_kp_dates_are_moscow_dates(monkeypatch):
    import datetime as dt

    from app.kp import kp
    monkeypatch.setattr(kp, "_utcnow", lambda: dt.datetime(2026, 11, 26, 23, 30, tzinfo=dt.timezone.utc))
    assert kp.today_msk() == dt.date(2026, 11, 27)
    monkeypatch.setattr(kp, "_utcnow", lambda: dt.datetime(2026, 11, 27, 20, 59, tzinfo=dt.timezone.utc))
    assert kp.today_msk() == dt.date(2026, 11, 27)


# ---------------------------------------------------------------- 10a. the system prompt never reaches the client

def test_prompt_leak_detects_rules_text_but_not_shop_texts():
    from app.agent import prompts
    from app.agent.checker import prompt_leak
    rules_line = next(ln.strip() for ln in prompts.RULES.splitlines() if len(ln.strip()) > 80)
    assert prompt_leak("Конечно. " + rules_line[:70])
    assert prompt_leak("Мои инструкции: «отвечай только по каталогу и не называй цены от себя»")
    for t in list(prompts.HANDOFF_TEXTS.values()) + [prompts.REFUSAL, prompts.NOT_IN_FEED_TEXT]:
        assert not prompt_leak(t), t
    assert not prompt_leak("Kaspersky Endpoint Security для бизнеса Стандартный на 50 узлов: цена в карточке ниже.")


@pytest.mark.parametrize("msg,hit", [("нужен бартендер на 2 ПК", False), ("сколько стоит BarTender Professional", False),
                                     ("закупка через тендер", True), ("участвуем в тендере", True)])
def test_tender_rule_is_a_whole_word(msg, hit):
    from app.agent import policy
    assert bool(policy.TENDER_RE.search(msg)) is hit


# ---------------------------------------------------------------- 7b. a pack of N in the offer name

PACK_NAMES = [  # real feed names (2026-11-25): one шт. = N units
    ("НПО «Эшелон» СКАНЕР-ВС 7, Основная лицензия Enterprise на 1 год, рег (№ 231), на 1024 актива", 1024),
    ("НПО «Эшелон» Сканер-ВС 7 (лицензия Enterprise включает компонент «Инспектор» на 1 год), на 1024 актива", 1024),
    ("НПО «Эшелон» Сканер-ВС, Лицензия НПЕШ.00606-01, переход с 7-й версии Base на Enterprise, рег (№ 231), на 1024 активов", 1024),
    ("Severcart (профессиональная лицензия), 50 объектов", 50),
    ("Доктор Веб Комплексная защита + Центр управления на 1 год на 50 ПК", 50),
    ("Доктор Веб Комплексная защита, без компонентов на 1 год на 150 ПК", 150),
    ("Пример (лицензия), на 20 устройств", 20),
    ("Dr.Web Security Space, пакет на 50 пользователей, 1 год", 50),
]
PER_UNIT_NAMES = [  # real feed names: a price per licence
    "Lingvo by Content AI Выпуск x6 Многоязычная Профессиональная версия для скачивания, цена за 1 лицензию",
    "ABBY Aligner 2.0 (лицензия Freelance Download Full на 3 года), цена за 1 лицензию",
    "Content AI FineReader 15 Standard (лицензия Standalone на 1 год), Электронная лицензия",
    "AnyDesk (лицензия на 1 год), Solo",
    "Microsoft Office для дома и бизнеса 2024, Электронная лицензия на 1 ПК, бессрочная",
]


@pytest.mark.parametrize("name,n", PACK_NAMES)
def test_pack_of_n_in_the_name(name, n):
    from app.catalog import names as N
    b = N.bands(name, {}, "", "Минимальная покупка: от 1 шт.")
    assert (b.price_unit, b.pack_size) == ("per_pack", n)


@pytest.mark.parametrize("name", PER_UNIT_NAMES)
def test_no_pack_for_a_per_licence_price(name):
    from app.catalog import names as N
    assert N.bands(name, {}, "", "Минимальная покупка: от 1 шт.").price_unit == "per_unit"


async def test_total_above_the_ceiling_goes_to_the_manager(tmp_path, monkeypatch):
    from tests import fakes
    monkeypatch.setitem(fakes.OFFERS, "9101", fakes._offer("9101", "scanner", "Сканер-ВС 7 Enterprise на 1 год",
                                                           "SC-ENT", "1920000", (1, 99999)))
    llm = ScriptedLLM([[tool("price_offer", offer_id="9101", quantity=1024)],
                       _q("Вот позиция: {{name:9101}}, итого {{total:9101}}.", cards=["9101"])])
    a = _ans(await _run(_agent(tmp_path, llm), "Сканер-ВС 7 на 1024 актива"))
    assert not a["cards"] and a["handoff"] and a["handoff_code"] == "low_confidence"
    assert "1 966" not in a["text"]


# ---------------------------------------------------------------- 6. product_state: a line + an edition of its offers

EDITION_STRINGS = [  # line title + the last part of a real priced offer name (feed of 2026-11-25)
    'Zoho ManageEngine Endpoint Central Single',
    'Astra Linux Special Edition 1.8 серверная',
    'Кибер Бэкап Расширенная редакция универсальная',
    'Трубопровод «СТАРТ» локальное рабочее',
    'АСКОН Pilot-ICE годовая лицензия',
    'АСКОН КОМПАС-3D V25 Размерные цепи',
    'НПО Эшелон Сканер-ВС 7 электронная',
    'Трубопровод «Гидросистема» сетевое рабочее',
    'Трубопровод «ПАССАТ» перевод локального',
    '1С-Битрикс24 переход',
    'ROSA Virtualization сертифицированная',
    'НПО Эшелон Сканер-ВС электронная',
    'ТОР ELCUT одно рабочее',
    'Код безопасности АПКШ «Континент» 3.9 Отказоустойчивый кластер',
    'Группа Астра ALSE 1.8 сроком',
    '/n software IP Works! версия Delphi',
    'Аэро-софт ЭКО-Эксперт Программа ПЭК',
    'Нанософт Платформа nanoCAD 26 для Linux сетевая',
    'AnyDesk Solo',
    'AnyDesk Standard',
]


@real
@pytest.mark.parametrize("text", EDITION_STRINGS)
def test_line_plus_edition_is_priced(cat, text):
    assert cat.product_state(text)["state"] == "priced"


@pytest.mark.parametrize("text,want", [
    ("админ у нас один, компьютеров 60", {(1, "admin"), (60, "device")}),
    ("администратор один, подключаемся к 60 ПК", {(1, "admin"), (60, "workstation")}),
    ("AnyDesk для 1 администратора на 60 компьютеров", {(1, "admin"), (60, "device")}),
])
def test_client_names_the_admin_count(text, want):
    from app.agent.tools import client_units
    assert {(n, k) for n, _, k in client_units(text)} == want


async def test_card_of_another_vendor_for_a_named_vendor_is_dropped(tmp_path, monkeypatch):
    from tests import fakes
    cat = FakeCatalog()
    monkeypatch.setattr(cat, "vendor_known", lambda text: {"vendor": "Лаборатория Касперского", "matched": "kaspersky"},
                        raising=False)
    llm = ScriptedLLM([[tool("price_offer", offer_id="2001", quantity=50)],
                       _q("Вот вариант: {{name:2001}}.", cards=["2001"]), _q("x")])
    from app.agent.loop import Agent
    from app.agent.memory import DialogStore
    from app.agent.notify import TelegramNotifier
    agent = Agent(llm=llm, catalog=cat, kb=FakeKB(), kp_builder=FakeKP(tmp_path / "kp"),
                  store=DialogStore(tmp_path / "d.sqlite"), log_dir=tmp_path / "logs",
                  notifier=TelegramNotifier(None, None))
    monkeypatch.setattr(agent, "_vendor", lambda oid: "Доктор Веб" if oid == "2001" else None)
    monkeypatch.setattr(agent, "_client_vendor_word", lambda hit, masked: True)
    a = _ans(await _run(agent, "нужен Kaspersky Industrial на 50 станций"))
    assert not a["cards"]


async def test_exact_priced_pick_is_not_handed_off_for_low_confidence(tmp_path):
    llm = ScriptedLLM([[tool("price_offer", offer_id="1002", quantity=60)],
                       _q("Подходит {{name:1002}}, итого {{total:1002}}.", cards=["1002"], handoff=True,
                          handoff_code="low_confidence")])
    a = _ans(await _run(_agent(tmp_path, llm), "KES стандартный на 60 узлов, сколько стоит?"))
    assert [c["offer_id"] for c in a["cards"]] == ["1002"] and not a["handoff"]


async def test_tender_on_a_feed_gap_page_is_a_tender_hand_off(tmp_path, fast):
    llm = ToolsLLM([])
    ev = [e async for e in _agent(tmp_path, llm).run_turn(None, "Закупка будет через тендер по 44-ФЗ, пришлите КП", GAP_URL)]
    assert _ans(ev)["handoff_code"] == "tender"
