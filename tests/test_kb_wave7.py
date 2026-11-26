"""Fix wave 7, item 7: questions about a Store order, key, documents or the personal cabinet get Store entries, not
entries of another Softline service (Softline Подписки), unless the client names that service. Questions paraphrased."""
import pytest

from app.kb.kb import KnowledgeBase

STORE = {"order_status", "electronic_delivery_time", "key_not_received", "accounting_documents", "lk_login",
         "download_invoice", "pay_invoice_lk", "orders_not_visible", "cancel_change_order", "reconciliation_act",
         "how_to_order", "physical_delivery", "edo", "get_invoice"}


@pytest.fixture(scope="module")
def kb(tmp_path_factory):
    return KnowledgeBase(db_path=tmp_path_factory.mktemp("kb") / "d.sqlite")


@pytest.mark.parametrize("q,want", [
    ("где посмотреть, в каком статусе мой заказ", "order_status"),
    ("а у вас в кабинете можно отследить заказ?", "order_status"),
    ("когда придёт лицензия после оплаты счёта", None),
    ("куда пришлют ключ, когда я оплачу", None),
    ("где взять закрывающие документы по заказу", "accounting_documents"),
    ("как зайти в личный кабинет магазина", "lk_login"),
    ("оплатил, а ключ так и не пришёл", "key_not_received"),
    ("где в кабинете скачать счёт", None),
    ("какие документы придут после покупки", None),
    ("заказ не отображается в моём кабинете", "orders_not_visible"),
])
def test_store_questions_get_store_entries(kb, q, want):
    hits = kb.search(q, k=3)
    assert hits, q
    top = hits[0]
    assert top.kind == "entry" and top.service == "store", (q, [(h.id, h.score) for h in hits])
    if want:
        assert top.id == want, (q, [(h.id, h.score) for h in hits])
    assert not top.id.startswith("subscription") and "subscriptions" not in top.source_url


def test_subscription_entry_only_when_the_service_is_named(kb):
    hits = kb.search("как оплатить продление в Softline Подписки", k=3)
    assert hits[0].id == "subscription_payment"
    hits = kb.search("закрывающие документы по сервису подписок Softline", k=3)
    assert hits[0].id == "subscription_closing_documents"


def test_every_entry_has_a_service():
    import yaml
    from app.kb.kb import ENTRIES_PATH

    entries = yaml.safe_load(ENTRIES_PATH.read_text(encoding="utf-8"))
    assert all(e.get("service") in ("store", "subscriptions") for e in entries)
    assert {e["id"] for e in entries if e["service"] == "subscriptions"} >= {"subscription_payment",
                                                                              "subscription_closing_documents"}
