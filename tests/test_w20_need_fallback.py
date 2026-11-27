"""Wave 20: a need dialog whose answer turn ends with no cards. The customer's scenario failed about 1 run in 20: the
model made only catalog_search calls on the slot-filling turn, never need_variants, and the answer was a cut
sentence «В каталоге я» + the operator line, with no cards. Real feed data (var/catalog.sqlite). Client phrases are
paraphrases, not real client chats."""
from __future__ import annotations

from pathlib import Path

import pytest

DB = Path(__file__).resolve().parent.parent / "var" / "catalog.sqlite"
real = pytest.mark.skipif(not DB.exists(), reason="needs var/catalog.sqlite")

FIRST = "не знаю, что нужно, но хотим защитить почту и файлы на 50 сотрудников"
SECOND = "Нужно на 50. У нас 50 рабочих станций Windows, 1 почтовый сервер, 1 файловый сервер."
CUT = {"text": "В каталоге я", "cards": [], "quick_replies": [], "sources": [], "handoff": False}


@pytest.fixture(scope="module")
def cat():
    from app.catalog.store import Catalog

    return Catalog(str(DB))


def _agent(cat, tmp_path, script):
    from app.agent.loop import Agent
    from app.agent.memory import DialogStore
    from tests.fakes import FakeKB, FakeKP, ScriptedLLM

    llm = ScriptedLLM(script)
    return Agent(llm=llm, catalog=cat, kb=FakeKB(), kp_builder=FakeKP(tmp_path / "kp"),
                 store=DialogStore(tmp_path / "d.sqlite"), log_dir=tmp_path / "logs"), llm


async def _need_dialog(agent):
    """Turn 1 as on the stand: the model calls need_variants, the gate refuses, the code asks the question."""
    events = [e async for e in agent.run_turn(None, FIRST, None)]
    ans = [e.data for e in events if e.type == "answer"][0]
    done = [e.data for e in events if e.type == "done"][0]
    assert not ans["cards"] and "?" in ans["text"]
    return done["dialog_id"]


def _first_turn():
    return [[("need_variants", {"category_ids": [650, 687, 3656], "quantity": 50})]]


@real
async def test_search_only_turn_with_a_cut_text_gets_the_code_pair(cat, tmp_path):
    agent, _ = _agent(cat, tmp_path, _first_turn() + [
        [("catalog_search", {"query": "защита почты почтовый сервер", "category_ids": [650, 3656], "quantity": 50})],
        [("catalog_search", {"query": "антивирус для компании рабочие места", "category_ids": [650, 687],
                             "quantity": 52})],
        CUT,
    ])
    did = await _need_dialog(agent)
    events = [e async for e in agent.run_turn(did, SECOND, None)]
    ans = [e.data for e in events if e.type == "answer"][0]
    cards = {c["offer_id"]: c for c in ans["cards"]}
    assert [c["offer_id"] for c in ans["cards"]][:2] == ["229556", "5066"], ans
    assert cards["229556"]["quantity"] == 1 and str(cards["229556"]["total"]).replace(" ", "") in ("80818.40",
                                                                                                    "80818.4")
    assert cards["5066"]["quantity"] == 50 and str(cards["5066"]["total"]).replace(" ", "") in ("384570",
                                                                                              "384570.00")
    assert "В каталоге я" not in ans["text"] and ans["handoff"] is False


@pytest.mark.parametrize("second", ["позовите оператора, пожалуйста", "а сколько идёт доставка?"])
@real
async def test_topic_change_turn_keeps_the_old_behaviour(cat, tmp_path, second):
    # the model (if the code calls it at all) returns the cut text: the fallback still must not force cards
    agent, _ = _agent(cat, tmp_path, _first_turn() + [CUT, CUT])
    did = await _need_dialog(agent)
    events = [e async for e in agent.run_turn(did, second, None)]
    ans = [e.data for e in events if e.type == "answer"][0]
    assert not ans["cards"], ans


@real
async def test_known_product_dialog_is_untouched(cat, tmp_path):
    agent, _ = _agent(cat, tmp_path, [
        {"text": "Сколько пользователей и на какой срок?", "cards": [], "quick_replies": [], "sources": [],
         "handoff": False},
        CUT,
    ])
    events = [e async for e in agent.run_turn(None, "нужен MDaemon Standard", None)]
    did = [e.data for e in events if e.type == "done"][0]["dialog_id"]
    events = [e async for e in agent.run_turn(did, "25 пользователей на год", None)]
    ans = [e.data for e in events if e.type == "answer"][0]
    assert "229556" not in [c["offer_id"] for c in ans["cards"]]
    assert "В каталоге я" not in ans["text"]


def test_cut_text_rule():
    from app.agent.loop import cut_text

    assert cut_text("В каталоге я")
    assert cut_text("Подобрал для вас")
    assert not cut_text("Сколько рабочих мест?")
    assert not cut_text("Да.")
    assert not cut_text("Под вашу задачу подобрал два варианта из каталога, цены в")  # 5+ words: not this rule
    assert not cut_text("{{name:229556}}")
