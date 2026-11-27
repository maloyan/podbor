"""Wave 12: batch 2 items F, G, C (code priority) and batch 3 item Q. Client texts are paraphrases; offer ids and
names are real feed data."""
from __future__ import annotations

import pytest

from app.agent import choice, policy
from app.agent.tools import client_said
from app.catalog import russian
from tests.test_agent_wave8 import W8Catalog, ctx_for

RUTOKEN = {"478140": "Актив Рутокен ЭЦП 3.0 3120, версия 3.0 3120 C, сертификат ФСБ",
           "478144": "Актив Рутокен ЭЦП 3.0 3120, версия 3.0 3120 C nano, сертификат ФСБ"}


# ---------------------------------------------------------------- F: a choice by a distinctive word of a card name

@pytest.mark.parametrize("text", ["берём nano", "берем нано", "давайте нано", "Nano берём", "ок, вариант нано"])
def test_nano_selects_the_nano_card(text):
    assert choice.name_match(text, RUTOKEN, set()) == "478144"


def test_word_common_to_all_cards_selects_nothing():
    assert choice.name_match("берём рутокен", RUTOKEN, set()) is None


def test_unmatched_distinctive_word_is_detected():
    # «берём микро»: a product word that names no shown card: never the first card by default
    assert choice.names_unknown_word("берём микро", RUTOKEN, set())
    assert not choice.names_unknown_word("да, оформляйте", RUTOKEN, set())
    assert not choice.names_unknown_word("берём", RUTOKEN, set())


# ---------------------------------------------------------------- Q: tender and procurement words

@pytest.mark.parametrize("text", [
    "мы госучреждение, нужно 300 лицензий",
    "закупка для ИОГВ",
    "нужна цена для НМЦК",
    "закупка через электронный аукцион",
    "бюджетное учреждение, нужен Astra",
    "у нас закупка, 300 конкурентных лицензий",
])
def test_procurement_words_let_the_model_hand_off_by_tender(text):
    ctx = ctx_for(W8Catalog(), text)
    assert client_said(ctx, "tender")


def test_strong_tender_words_in_tender_re():
    for t in ("закупка для ИОГВ", "нужна НМЦК", "электронный аукцион"):
        assert policy.TENDER_RE.search(t), t
    assert not policy.TENDER_RE.search("иогвард")  # whole word only


# ---------------------------------------------------------------- C: a later rule changes the hand-off reason

def test_tender_code_wins_over_not_in_catalog():
    assert policy.code_wins("tender", "not_in_catalog")
    assert policy.code_wins("tender", "no_price")
    assert not policy.code_wins("not_in_catalog", "tender")
    assert not policy.code_wins("no_price", "no_price")
    assert not policy.code_wins(None, "tender")


# ---------------------------------------------------------------- G: Russian vendors

def test_digt_cryptoarm_is_russian():
    ok, src, url = russian.russian_info("Digt", "Антивирусы и безопасность / Программы для защиты информации", {},
                                        "КриптоАРМ")
    assert ok and "российский вендор" in (src or "")
    assert "PROD_NAME=" in url


async def test_tender_turn_recomputes_the_code_of_a_handed_off_dialog(tmp_path, monkeypatch):
    from tests.test_agent_wave8 import make_agent, run
    monkeypatch.setenv("FAST_PATHS", "1")
    monkeypatch.setenv("PREFETCH", "1")
    agent, llm = make_agent(tmp_path, [])
    st = agent.store
    did = st.create()
    st.add_message(did, "user", "ContentReader PDF 16 на 300 мест", masked="ContentReader PDF 16 на 300 мест")
    st.add_message(did, "assistant", "Передал менеджеру.", meta={"handoff": True, "handoff_code": "not_in_catalog"})
    st.set_status(did, "handoff", reason="нет в каталоге", code="not_in_catalog")
    await run(agent, "это закупка по 44-ФЗ, нужна цена для НМЦК", did)
    assert st.get(did)["handoff_code"] == "tender"
    assert llm.seen == []
