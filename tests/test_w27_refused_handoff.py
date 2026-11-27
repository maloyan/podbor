"""Wave 27: a hand-off that the MODEL requested with NO card, while the tools of this turn hold priced lines of the
product the client named, is refused; the code serves the turn (final run, cust-2-mdaemon-standard dialog 2:
pick_offer = ambiguous on the term, then handoff(low_confidence)). Real feed data (var/catalog.sqlite). Client phrases
are paraphrases, not real client chats."""
from __future__ import annotations

from pathlib import Path

import pytest

DB = Path(__file__).resolve().parent.parent / "var" / "catalog.sqlite"
real = pytest.mark.skipif(not DB.exists(), reason="needs var/catalog.sqlite")

LINE = "alt-n-technologies-ltd/mdaemon-messaging-server"
OPERATOR_TEXT = {"text": "MDaemon Messaging Server на 20 пользователей есть в каталоге. Чтобы не ошибиться, я передал "
                         "вопрос оператору, он ответит здесь.", "cards": [], "quick_replies": [], "sources": [],
                 "handoff": True, "confidence": "low"}


@pytest.fixture(scope="module")
def cat():
    from app.catalog.store import Catalog

    return Catalog(str(DB))


@pytest.fixture(autouse=True)
def _fast(monkeypatch):
    monkeypatch.setenv("FAST_PATHS", "1")
    monkeypatch.setenv("PREFETCH", "1")


def _agent(cat, tmp_path, script):
    from app.agent.loop import Agent
    from app.agent.memory import DialogStore
    from tests.fakes import FakeKB, FakeKP, ScriptedLLM

    llm = ScriptedLLM(script)
    return Agent(llm=llm, catalog=cat, kb=FakeKB(), kp_builder=FakeKP(tmp_path / "kp"),
                 store=DialogStore(tmp_path / "d.sqlite"), log_dir=tmp_path / "logs"), llm


async def _turn(agent, did, msg):
    ev = [e async for e in agent.run_turn(did, msg, None)]
    ans = [e.data for e in ev if e.type == "answer"][0]
    did = [e.data for e in ev if e.type == "done"][0]["dialog_id"]
    return did, ans, [e.data["tool"] for e in ev if e.type == "step"]


def _turn2(handoff_args):
    return [[("catalog_search", {"query": "MDaemon Messaging Server"})],
            [("pick_offer", {"line_id": LINE, "quantity": 20})],
            [("handoff", handoff_args)],
            dict(OPERATOR_TEXT)]


@real
async def test_mdaemon_turn_two_asks_the_term_then_one_year_gives_19576(cat, tmp_path):
    agent, llm = _agent(cat, tmp_path, _turn2({"reason": "ambiguous", "code": "low_confidence"}) + [
        [("pick_offer", {"line_id": LINE, "quantity": 20, "slots": {"term_months": 12, "org_type": "commercial"}})],
        {"text": "Подходит {{name:19576}}.", "cards": ["19576"], "quick_replies": [], "sources": ["offer:19576"],
         "handoff": False}])
    did, a1, _ = await _turn(agent, None, "нужен MDaemon Standard")
    assert not a1["handoff"]
    did, a2, steps = await _turn(agent, did, "Нужно на 20. Нужно: MDaemon Messaging Server.")
    assert a2["handoff"] is False and "handoff_refused" in steps
    assert "оператор" not in a2["text"].lower() and "менеджер" not in a2["text"].lower()
    assert a2["cards"] or "срок" in a2["text"].lower()
    assert agent.store.get(did)["status"] != "handoff"
    did, a3, _ = await _turn(agent, did, "1 год")
    cards = {c["offer_id"]: c for c in a3["cards"]}
    assert "19576" in cards and float(cards["19576"]["total"]) == pytest.approx(77556)
    assert a3["handoff"] is False


@real
async def test_operator_ask_keeps_the_handoff(cat, tmp_path):
    agent, _ = _agent(cat, tmp_path, _turn2({"reason": "клиент просит оператора", "code": "client_request"}))
    did, _, _ = await _turn(agent, None, "нужен MDaemon Standard")
    did, a2, steps = await _turn(agent, did, "Нужно на 20, MDaemon Messaging Server, соедините с оператором")
    assert a2["handoff"] is True and "handoff_refused" not in steps


@real
async def test_procedural_question_keeps_the_handoff(cat, tmp_path):
    agent, _ = _agent(cat, tmp_path, [
        [("catalog_search", {"query": "MDaemon Messaging Server"})],
        [("handoff", {"reason": "вопрос об оплате", "code": "low_confidence"})],
        {"text": "Передал вопрос менеджеру.", "cards": [], "quick_replies": [], "sources": [], "handoff": True}])
    did, a, steps = await _turn(agent, None, "MDaemon Messaging Server: как оплатить по счёту?")
    assert "handoff_refused" not in steps


@real
def test_unpriced_product_keeps_the_handoff(cat, tmp_path):
    """No priced line of the named product in the turn's tool results: nothing to serve, the hand-off stays."""
    import asyncio

    from app.agent.checker import Seen
    from app.agent.tools import ToolContext

    agent, _ = _agent(cat, tmp_path, [])
    ctx = ToolContext(catalog=cat, kb=None, kp_builder=None, store=agent.store, dialog_id="d", seen=Seen(), picks={},
                      client_text="Нужно: Тестовый Продукт Без Цены на 20")
    ctx.handoff = {"code": "low_confidence"}
    assert asyncio.run(agent._serve_refused_handoff(ctx, ctx.client_text, 20, None)) is None
    ctx.handoff = {"code": "no_price"}
    assert not agent._model_handoff_droppable(ctx, {}, "no_price", "Нужно на 20", False, False, False)
