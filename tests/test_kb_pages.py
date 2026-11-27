"""Tests for the post-purchase entries and the page fallback of the knowledge base.

All client phrasings here are our own paraphrases. The real request texts are
task data and stay out of git.
"""
import re
from pathlib import Path

import pytest

from app.kb import kb as kbmod
from app.kb.kb import KBHit, KnowledgeBase

ROOT = Path(__file__).resolve().parents[1]
PAGES = ROOT / "app" / "kb" / "pages"

DOCS = "https://docs.softline.com/ru-ru/"
STORE = "https://store.softline.ru/delivery_info/"


@pytest.fixture(scope="module")
def kb(tmp_path_factory):
    db = tmp_path_factory.mktemp("kbp") / "dialogs.sqlite"
    return KnowledgeBase(db_path=str(db))


# --- new curated entries (post-purchase questions) ---------------------------

NEW_ENTRIES = [
    ("забыл пароль от личного кабинета, как войти?", "lk_login"),
    ("как зарегистрироваться в личном кабинете софтлайн", "lk_login"),
    ("не могу войти в кабинет lk.softline.ru", "lk_login"),
    ("как оплатить онлайн уже выставленный счет в кабинете", "pay_invoice_lk"),
    ("пропала кнопка оплаты, счету больше месяца", "pay_invoice_lk"),
    ("где скачать счет по моему заказу?", "download_invoice"),
    ("счет потерялся, где его взять", "download_invoice"),
    ("нужен акт сверки взаиморасчетов", "reconciliation_act"),
    ("где взять закрывающие документы по подписке за месяц", "subscription_closing_documents"),
    ("нужна счет-фактура на аванс по подписке", "subscription_closing_documents"),
    ("не вижу свой заказ в личном кабинете", "orders_not_visible"),
    ("как видеть заказы всех сотрудников компании в кабинете", "orders_not_visible"),
    ("не могу дозвониться, как связаться с менеджером магазина?", "store_contacts"),
    ("в какое время работает интернет-магазин", "store_contacts"),
    # Old entries, the post-purchase phrasings the owner named.
    ("что значит статус заказа ожидает оплаты", "order_status"),
    ("где скачать дистрибутив после покупки?", "key_not_received"),
    ("как зачислить оплату по платежке на баланс подписки", "subscription_payment"),
    ("где скачать закрывающие документы в личном кабинете", "accounting_documents"),
]


@pytest.mark.parametrize("query,expected", NEW_ENTRIES)
def test_new_entries_top2(kb, query, expected):
    hits = [h for h in kb.search(query, k=3) if h.kind == "entry"]
    assert expected in [h.id for h in hits[:2]], [(h.id, h.score) for h in hits]


def test_post_purchase_answers_name_the_cabinet_place(kb):
    """Post-purchase answers name the lk.softline.ru section and the button."""
    must = {
        "order_status": ["lk.softline.ru", "«Счета и платежи»"],
        "accounting_documents": ["«Счета и платежи»", "«Закрывающие документы»"],
        "key_not_received": ["«Дистрибутивы и ключи»", "«К продукту»"],
        "pay_invoice_lk": ["«Счета и платежи»", "«Оплатить онлайн»", "«Скачать счет»"],
        "download_invoice": ["«Счета и платежи»", "«Скачать счет»"],
        "lk_login": ["lk.softline.ru", "«Создать аккаунт»"],
    }
    by_id = {e["id"]: e for e in kb.entries}
    for eid, parts in must.items():
        for part in parts:
            assert part in by_id[eid]["answer"], (eid, part)


# --- page fallback ------------------------------------------------------------

PAGE_ONLY = [
    ("груз пришел поврежденным через транспортную компанию, что делать", STORE),
    ("какая доверенность нужна, чтобы забрать товар за организацию", STORE),
    ("как изменить день создания заказа на продление подписки", DOCS + "subscriptions/"),
    ("что будет с подпиской microsoft nce, если не оплатить продление", DOCS + "subscriptions/auto-renewal"),
    ("где в панели управления посмотреть историю баланса", DOCS + "subscriptions/accounting-documents"),
    ("как отменить пролонгацию подписки", DOCS + "subscriptions/prolongation"),
    ("где посмотреть правила корпоративных программ лицензирования", DOCS + "lk/agreements"),
    ("подарочный сертификат можно потратить на доставку?", STORE),
]


@pytest.mark.parametrize("query,url", PAGE_ONLY)
def test_page_fallback_hit(kb, query, url):
    hits = kb.search(query, k=3)
    pages = [h for h in hits if h.kind == "page"]
    assert pages, [(h.id, h.kind, h.score) for h in hits]
    assert any(h.source_url.startswith(url) for h in pages), [(h.id, h.source_url) for h in pages]


def test_page_hit_fields(kb):
    hit = next(h for h in kb.search("как отменить пролонгацию подписки", k=3) if h.kind == "page")
    assert isinstance(hit, KBHit)
    assert re.fullmatch(r"page-[a-z0-9-]+-\d+", hit.id)
    assert hit.source_url.startswith("https://")
    assert hit.source_title and hit.question.startswith(hit.source_title)
    assert hit.handoff is False
    assert 0 < hit.score <= kbmod.PAGE_WEIGHT
    assert 0 < len(hit.answer) <= 350
    assert hit.answer.rstrip().endswith((".", "!", "?", "…"))
    for noise in ("<!--", "##", "**", "\n"):
        assert noise not in hit.answer


def test_kbhit_default_kind():
    hit = KBHit("x", "q", "a", "https://x", "t", False, 0.5)
    assert hit.kind == "entry"


# Product card copies: the source of an entry only, not indexed as page chunks (<!-- index: no -->).
INDEX_NO = {"store-microsoft-365-personal", "store-kripto-pro-cryptopro-csp", "store-microsoft-windows-professional-11"}


def test_chunks_shape(kb):
    chunks = kb.chunks
    assert 40 <= len(chunks) <= 200
    files = {p.stem for p in PAGES.glob("*.md")}
    assert {c["stem"] for c in chunks} == files - INDEX_NO
    for c in chunks:
        assert len(c["text"]) <= 1200, c["id"]
        assert "<!--" not in c["text"]


def test_no_pages_dir(tmp_path):
    empty = tmp_path / "pages"
    empty.mkdir()
    kb = KnowledgeBase(db_path=str(tmp_path / "d.sqlite"), pages_dir=empty)
    assert kb.chunks == []
    assert all(h.kind == "entry" for h in kb.search("как отменить пролонгацию подписки"))


# --- ranking: curated entries above page chunks ---------------------------------

@pytest.mark.parametrize(
    "query",
    [
        "как получить закрывающие документы",
        "как оплатить заказ",
        "как продлить подписку, если счет оплачен банковским переводом",
        "как запросить у вас коммерческое предложение",
    ],
)
def test_entries_rank_above_pages(kb, query):
    """The top hit is a curated entry; a page goes above an entry only with a higher score."""
    hits = kb.search(query, k=3)
    assert hits and hits[0].kind == "entry", [(h.id, h.score) for h in hits]
    for i, h in enumerate(hits):
        if h.kind == "page":
            assert h.score <= kbmod.PAGE_WEIGHT
            for e in hits[i + 1:]:
                if e.kind == "entry":
                    assert h.score > e.score, [(x.id, x.score) for x in hits]


def test_same_text_entry_beats_page(kb):
    """Entry cancel_change_order and the page chunk say the same; the entry ranks first."""
    hits = kb.search("как отменить заказ", k=3)
    ids = [h.id for h in hits]
    assert ids[0] == "cancel_change_order", ids
    page = [h for h in hits if h.source_url.endswith("/lk/cancel-order") and h.kind == "page"]
    assert page and page[0].score < hits[0].score


# --- negatives: product price / selection questions get no hit at all ---------

@pytest.mark.parametrize(
    "query",
    [
        "сколько стоит касперский на 50 пк",
        "нужен MDaemon Standard",
        "хотим защитить почту и файлы на 50 сотрудников",
        "сколько стоит kaspersky endpoint security на 50 пк",
        "подберите антивирус для небольшой фирмы",
        "чем отличается redcheck professional от enterprise",
        "нужен ноутбук huawei matebook d 16",
        "лицензия astra linux смоленск на 10 рабочих мест",
        "secret net studio для windows без антивируса",
        "криптопро csp 5.0 бессрочная на одно рабочее место",
        "какой офис подойдет для работы с макросами",
    ],
)
def test_product_questions_no_hit(kb, query):
    hits = kb.search(query, k=3)
    assert hits == [], [(h.id, h.kind, h.score) for h in hits]
