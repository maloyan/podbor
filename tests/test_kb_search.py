"""Tests for the knowledge base (module D). No network."""
from pathlib import Path

import pytest
import yaml

from app.kb.kb import KBHit, KnowledgeBase

ROOT = Path(__file__).resolve().parents[1]
ENTRIES = ROOT / "app" / "kb" / "entries.yaml"
PAGES = ROOT / "app" / "kb" / "pages"

# Client phrasings written after the classes of the real requests (paraphrased:
# the real request texts are task data and stay out of git). Expected entry id.
REAL = [
    ("цены на сайте указаны с ндс?", "price_vat"),
    ("документы выставляет пао софтлайн или ооо софтлайн решения?", "seller_entity"),
    ("счет оплатили вчера, сколько ждать ключ?", "key_not_received"),
    ("как доставят бухгалтерские документы на купленное по", "accounting_documents"),
    ("как запросить у вас коммерческое предложение?", "get_kp"),
    ("можно заказать с доставкой в другой регион?", "physical_delivery"),
    ("где взять договор к счёту?", "contract_offer"),
    ("счет оплачен, а ссылка для установки программы не приходит", "key_not_received"),
    ("как купить отечественное по на перепродажу на маркетплейсе", "resale_marketplace"),
    ("могу ли я купить astra linux как физ. лицо?", "private_person_buy"),
    ("самозанятый может купить эту лицензию?", "self_employed_ip"),
    ("как долго вы будете выставлять счёт?", "invoice_timing"),  # 2026-11-27: its own entry (was request_waiting)
    ("нужен счёт за программу, покупаем на юр. лицо", "get_invoice"),
    ("покупаю у вас не первый раз, возможна персональная скидка?", "discounts"),
    ("купили антивирус для дома, как отказаться от пользования и вернуть деньги?", "refund"),
    ("не уверена, что смогу установить сама. есть помощь с установкой?", "tech_support_install"),
    ("важна техническая поддержка продукта, у вас есть такие услуги?", "tech_support_install"),
    ("мы оплатили счет, можно ли возобновить подписку?", "subscription_payment"),
]


@pytest.fixture(scope="module")
def kb(tmp_path_factory):
    db = tmp_path_factory.mktemp("kb") / "dialogs.sqlite"
    return KnowledgeBase(db_path=str(db))


@pytest.mark.parametrize("query,expected", REAL)
def test_real_phrasings_hit_top2(kb, query, expected):
    hits = kb.search(query, k=2)
    assert hits, f"no hit for {query!r}"
    assert expected in [h.id for h in hits], [(h.id, round(h.score, 2)) for h in hits]


def test_hit_fields(kb):
    hit = kb.search("как оплатить заказ картой", k=1)[0]
    assert isinstance(hit, KBHit)
    assert hit.id == "payment_methods"
    assert hit.answer and hit.question and hit.source_url.startswith("https://")
    assert hit.source_title
    assert hit.handoff is False
    assert hit.score > 0


@pytest.mark.parametrize(
    "query",
    [
        "какая погода завтра в Ереване",
        "напиши стихотворение про кота",
        "рецепт борща со сметаной",
        # Product selection questions belong to the catalog, not to the KB.
        "сколько стоит kaspersky endpoint security на 50 пк",
        "нужен MDaemon Standard",
        "хотим защитить почту и файлы на 50 сотрудников",
    ],
)
def test_off_topic_has_no_hit(kb, query):
    assert kb.search(query) == []


def test_empty_query(kb):
    assert kb.search("") == []
    assert kb.search("   ??? ") == []


def _page_urls():
    urls = {}
    for p in PAGES.glob("*.md"):
        first = p.read_text(encoding="utf-8").splitlines()[0]
        assert first.startswith("<!-- url: "), p
        urls[first[len("<!-- url: "):-len(" -->")].strip()] = p
    return urls


def test_every_entry_has_fetched_source():
    entries = yaml.safe_load(ENTRIES.read_text(encoding="utf-8"))
    urls = _page_urls()
    # 60: room for the post-purchase entries (2026-11-26) and the replay themes (2026-11-27).
    assert 20 <= len(entries) <= 60
    ids = [e["id"] for e in entries]
    assert len(ids) == len(set(ids))
    for e in entries:
        assert e["source_url"] in urls, e["id"]
        assert 3 <= len(e["question_forms"]) <= 6, e["id"]
        assert e["answer"].strip() and e["source_title"].strip()
        assert str(e["read_date"]) in ("2026-11-26", "2026-11-27")
        if e.get("handoff"):
            assert "уточнит менеджер" in e["answer"], e["id"]


def test_page_titles_match_entries():
    entries = yaml.safe_load(ENTRIES.read_text(encoding="utf-8"))
    urls = _page_urls()
    for e in entries:
        text = urls[e["source_url"]].read_text(encoding="utf-8")
        assert f"<!-- title: {e['source_title']} -->" in text, e["id"]


def test_handoff_entries_flagged(kb):
    hit = kb.search("закупка по 44-ФЗ, мы бюджетная организация", k=1)[0]
    assert hit.id == "public_procurement"
    assert hit.handoff is True


def test_unanswered_log(tmp_path):
    db = tmp_path / "sub" / "d.sqlite"
    kb = KnowledgeBase(db_path=str(db))
    assert kb.unanswered() == []
    kb.log_unanswered("dlg-1", "можно ли оплатить биткоинами?")
    kb.log_unanswered("dlg-2", "есть ли офис в Алматы?")
    rows = kb.unanswered()
    assert [r["question"] for r in rows] == ["можно ли оплатить биткоинами?", "есть ли офис в Алматы?"]
    assert rows[0]["dialog_id"] == "dlg-1"
    assert rows[0]["created_at"]
    # A second instance on the same file sees the rows.
    assert len(KnowledgeBase(db_path=str(db)).unanswered()) == 2
