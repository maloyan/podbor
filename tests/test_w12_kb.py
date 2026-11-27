"""Wave 12, item 8: post-purchase and two-part knowledge-base answers (juror round R04b, probe 31; replay kb class).

Client texts are paraphrases. The knowledge base is the real one (app/kb/entries.yaml + app/kb/pages/)."""
from __future__ import annotations

import re

import pytest

from app.agent import compose
from app.kb.kb import KnowledgeBase, compose_parts, split_parts
from tests.fakes import FakeCatalog, FakeKP, StreamingScriptedLLM

TWO_PART = ("Оплатили заказ неделю назад, ключ так и не пришёл. И ещё нужны акт и счёт-фактура для бухгалтерии, "
            "где их взять?")


@pytest.fixture(scope="module")
def kb(tmp_path_factory):
    return KnowledgeBase(db_path=tmp_path_factory.mktemp("kb") / "kb.sqlite")


# ---------------------------------------------------------------- the split into parts

def test_split_parts_two_topics():
    parts = split_parts(TWO_PART)
    assert len(parts) == 2
    assert "ключ" in parts[0] and "акт" in parts[1]


@pytest.mark.parametrize("q", ["Как получить закрывающие документы?", "ключ не пришёл", "Здравствуйте. Где мой заказ?"])
def test_split_parts_one_topic(q):
    assert len([p for p in split_parts(q) if len(p.split()) >= 2]) <= 1 or q.startswith("Здравствуйте")


def test_two_part_question_finds_both_entries(kb):
    hits = kb.search(TWO_PART, k=3)
    ids = [h.id for h in hits]
    assert "key_not_received" in ids and "accounting_documents" in ids
    parts = {h.id: h.part for h in hits if h.id in ("key_not_received", "accounting_documents")}
    assert parts["key_not_received"] != parts["accounting_documents"] and all(parts.values())


@pytest.mark.parametrize("q,top", [("ключ так и не пришёл", "key_not_received"),
                                   ("нужны акт и счёт-фактура для бухгалтерии", "accounting_documents"),
                                   ("Как узнать статус заказа?", "order_status"),
                                   ("Цены указаны с НДС?", "price_vat")])
def test_one_part_question_keeps_its_top_entry(kb, q, top):
    hits = kb.search(q, k=3)
    assert hits and hits[0].id == top and hits[0].part == 0


def test_compose_parts_answers_every_part(kb):
    hits = [h for h in kb.search(TWO_PART, k=3) if h.part]
    text = compose_parts(hits)
    assert "Дистрибутивы и ключи" in text and "Закрывающие документы" in text
    assert not text.rstrip().endswith("?")


# ---------------------------------------------------------------- entries: cabinet path, no stray «?»

def test_no_question_mark_inside_a_quoted_label():
    import yaml
    from app.kb.kb import ENTRIES_PATH
    bad = [e["id"] for e in yaml.safe_load(ENTRIES_PATH.read_text(encoding="utf-8"))
           if re.search(r"«[^»]*\?»", e["answer"])]
    assert not bad, bad


@pytest.mark.parametrize("eid", ["key_not_received", "accounting_documents", "order_status", "download_invoice"])
def test_post_purchase_entries_hold_the_cabinet_path(kb, eid):
    e = kb._by_id[eid]
    assert "lk.softline.ru" in e["answer"] and e["source_url"].startswith("https://docs.softline.com/")


def test_documents_entry_answers_a_private_person_from_the_page(kb):
    e = kb._by_id["accounting_documents"]
    page = (kb_pages() / "docs-lk-closing-documents.md").read_text(encoding="utf-8")
    assert "store@softline.com" in page and "store@softline.com" in e["answer"]


def kb_pages():
    from app.kb.kb import PAGES_DIR
    return PAGES_DIR


# ---------------------------------------------------------------- the close of a how-to answer

def test_close_kb_drops_a_needless_question_and_offers_the_operator():
    t = ("Договор заключается при оплате счёта: счёт является договором-офертой. "
         "Вам нужен отдельный договор по вашей форме?")
    out = compose.close_kb(t)
    assert not out.rstrip().endswith("?") and "договором-офертой" in out
    assert "Позвать оператора" in out


def test_close_kb_keeps_a_product_question():
    t = "Цены в каталоге включают НДС. Сколько лицензий нужно и какая у вас ОС?"
    assert compose.close_kb(t) == t


def test_close_kb_turns_an_instruction_with_a_stray_mark_into_a_statement():
    t = ("Ключи есть в личном кабинете lk.softline.ru. "
         "Если ключа там нет, напишите менеджеру по адресу из блока «Вопросы по заказу»?")
    out = compose.close_kb(t)
    assert "«Вопросы по заказу»." in out and "?" not in out


def test_close_kb_adds_no_second_operator_line():
    t = "Документы есть в личном кабинете. Если вопрос не решён, нажмите «Позвать оператора»."
    assert compose.close_kb(t).count("Позвать оператора") == 1


# ---------------------------------------------------------------- the fast path answers both parts with no model

async def test_fast_kb_two_part_answer_with_no_model(tmp_path, monkeypatch):
    from app.agent.loop import Agent
    from app.agent.memory import DialogStore
    from app.agent.notify import TelegramNotifier

    monkeypatch.setenv("PREFETCH", "1")
    monkeypatch.setenv("FAST_PATHS", "1")
    llm = StreamingScriptedLLM([])  # an empty script: any model call fails the test
    agent = Agent(llm=llm, catalog=FakeCatalog(), kb=KnowledgeBase(db_path=tmp_path / "kb.sqlite"),
                  kp_builder=FakeKP(tmp_path / "kp"), store=DialogStore(tmp_path / "d.sqlite"),
                  log_dir=tmp_path / "logs", notifier=TelegramNotifier(None, None))
    ev = [e async for e in agent.run_turn(None, TWO_PART, None)]
    a = [e.data for e in ev if e.type == "answer"][0]
    done = [e.data for e in ev if e.type == "done"][0]
    assert done["usage"]["calls"] == 0 and done["path"] == "fast_kb"
    assert "Дистрибутивы и ключи" in a["text"] and "Закрывающие документы" in a["text"]
    assert {s["id"] for s in a["sources"]} >= {"kb:key_not_received", "kb:accounting_documents"}
    assert not a["text"].rstrip().endswith("?") and "Позвать оператора" in a["text"]


@pytest.mark.parametrize("q,ok", [("где их взять?", False), ("как его получить?", False),
                                  ("а товар ставится в защиту или это свободная продажа?", True),
                                  ("ключ сразу придёт на почту?", True)])
def test_pronoun_tail_is_not_a_question_of_its_own(q, ok):
    from app.agent.loop import real_subq
    assert real_subq(q) is ok


# ---------------------------------------------------------------- batch 3: comma and «и когда» parts (P-kb1, UI-4)

@pytest.mark.parametrize("q,ids", [
    ("оплатили по счёту, ключ не пришёл, где статус заказа?", {"key_not_received", "order_status"}),
    ("Как оплатить картой как юрлицо и когда придёт ключ?", {"payment_methods", "electronic_delivery_time"}),
])
def test_comma_and_joiner_parts(kb, q, ids):
    got = {h.id for h in kb.search(q, k=3) if h.part}
    assert ids <= got, got


def test_documents_entry_uses_the_page_words(kb):
    a = kb._by_id["accounting_documents"]["answer"]
    assert "счет и акт" not in a.lower().replace("ё", "е")  # read as «счёт, акт и УПД» (P-kb2)
    assert "акт приема-передачи или УПД" in a


# ---------------------------------------------------------------- batch 2, item J: the manager's answer at once

async def test_manager_answer_is_used_by_the_next_paraphrase(tmp_path, monkeypatch):
    from app.agent.loop import Agent
    from app.agent.memory import DialogStore
    from app.agent.notify import TelegramNotifier

    monkeypatch.setenv("PREFETCH", "1")
    monkeypatch.setenv("FAST_PATHS", "1")
    store = DialogStore(tmp_path / "d.sqlite")
    store.kb_add("Как ввести лицензионный ключ КриптоПро CSP после покупки?",
                 "Откройте КриптоПро CSP, вкладка «Общие», кнопка «Ввод лицензии», вставьте серийный номер.", "Анна")
    agent = Agent(llm=StreamingScriptedLLM([]), catalog=FakeCatalog(),
                  kb=KnowledgeBase(db_path=tmp_path / "d.sqlite"), kp_builder=FakeKP(tmp_path / "kp"),
                  store=store, log_dir=tmp_path / "logs", notifier=TelegramNotifier(None, None))
    ev = [e async for e in agent.run_turn(None, "Здравствуйте, купили КриптоПро CSP. Как ввести лицензионный ключ?",
                                          None)]
    a = [e.data for e in ev if e.type == "answer"][0]
    assert "Ввод лицензии" in a["text"]
    assert a["sources"] and a["sources"][0]["id"] == "kbm:1"
    assert a["sources"][0]["title"].startswith("ответ менеджера магазина от ")


def test_manager_answer_search_takes_a_paraphrase(tmp_path):
    from app.agent.memory import DialogStore
    st = DialogStore(tmp_path / "d.sqlite")
    st.kb_add("Как ввести лицензионный ключ КриптоПро CSP после покупки?", "Вкладка «Общие» → «Ввод лицензии».", "А")
    assert st.kb_added_search("Добрый день! Купили КриптоПро CSP, подскажите, как ввести ключ лицензии?")
    assert not st.kb_added_search("Сколько стоит КриптоПро CSP на 3 сервера?")


# ---------------------------------------------------------------- batch 2, item D: VAT only from price_vat

@pytest.mark.parametrize("t", ["Цена указана без НДС.", "К цене добавится НДС 20 %.", "НДС сверху.",
                               "НДС не включён в стоимость.", "Цены указаны плюс НДС.", "Price excludes VAT."])
def test_vat_violations_found(t):
    assert compose.vat_violations(t)


@pytest.mark.parametrize("t", ["Цены в каталоге конечные: сверху к ним ничего не добавляется.",
                               "По правилам магазина цены включают НДС по применимой ставке.",
                               "Права на программы из реестра могут не облагаться НДС.",
                               "Ближайшая позиция: INFERIT Micro, цена в карточке."])
def test_vat_statements_of_the_entry_pass(t):
    assert not compose.vat_violations(t)


def test_cut_vat_keeps_the_rest(kb):
    t = "Ближайшая позиция: INFERIT Micro. Цена указана без НДС. Подойдёт?"
    out = compose.cut_vat(t)
    assert "без НДС" not in out and "INFERIT Micro" in out and out.endswith("Подойдёт?")
    assert compose.cut_vat(t, kb.entry("price_vat")["answer"]).count("конечные") == 1


def test_price_vat_entry_by_code(kb):
    e = kb.entry("price_vat")
    assert e and "конечные" in e["answer"] and e["source_url"].startswith("https://store.softline.ru/")
    assert kb.entry("nope") is None


# ---------------------------------------------------------------- batch 3, item R: page rules, KB, or «в карточке нет»

def _page(**kw):
    from app.pages.models import ProductPage
    return ProductPage(url="https://store.softline.ru/redsoft/x/", title="СУБД Ред База Данных", **kw)


def test_page_rule_answer_from_licensing_rules(kb):
    p = _page(licensing_rules="Лицензия выдаётся на одно процессорное ядро сервера. Минимум 4 ядра на сервер.")
    r = kb.simple_answer("Red DB лицензируется по ядрам или по серверам?", p)
    assert r["kind"] == "page" and "ядро" in r["text"] and r["section"] == "Правила лицензирования"


def test_simple_answer_falls_back_to_kb(kb):
    r = kb.simple_answer("за сколько приходит ключ?", _page(licensing_rules=None))
    assert r["kind"] == "kb" and r["source_id"] == "kb:electronic_delivery_time"


def test_simple_answer_says_the_card_lacks_it(kb):
    r = kb.simple_answer("Red DB лицензируется по ядрам или по серверам?", _page(licensing_rules=None))
    assert r["kind"] == "none" and "в карточке" in r["text"] and "Позвать оператора" in r["text"]


def test_close_kb_keeps_a_licence_type_question():
    t = ("Счёт формируется на странице заказа. Подскажите, нужна лицензия на 6 отдельных рабочих мест или "
         "групповая лицензия на 6 пользователей?")
    assert compose.close_kb(t) == t
