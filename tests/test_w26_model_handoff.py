"""Wave 26: a hand-off that the MODEL requested through the handoff tool next to priced cards that serve the client
is dropped (abmix cust-1-mail-files-50, turn 2: the right pair AND a hand-off). Hand-offs for special terms, an operator
ask, an unpriced asked row or with no card stay. Real feed data (var/catalog.sqlite). Client phrases are paraphrases,
not real client chats."""
from __future__ import annotations

from pathlib import Path

import pytest

DB = Path(__file__).resolve().parent.parent / "var" / "catalog.sqlite"
real = pytest.mark.skipif(not DB.exists(), reason="needs var/catalog.sqlite")

FIRST = "не знаю, что нужно, но хотим защитить почту и файлы на 50 сотрудников"
SECOND = "Нужно на 50. У нас 50 рабочих станций Windows, 1 почтовый сервер, 1 файловый сервер."
NEED = ("need_variants", {"category_ids": [650, 687, 3656], "quantity": 50})
PROMISE = "Передал запрос менеджеру, он проверит конфигурацию и ответит здесь."
PAIR_ANSWER = {"text": "Два варианта на 50 рабочих мест: {{name:229556}} и {{name:5066}}. " + PROMISE,
               "cards": ["229556", "5066"], "quick_replies": [], "sources": ["offer:229556", "offer:5066"],
               "handoff": True, "confidence": "medium"}


@pytest.fixture(scope="module")
def cat():
    from app.catalog.store import Catalog

    return Catalog(str(DB))


def _agent(cat, tmp_path, script):
    from app.agent.loop import Agent
    from app.agent.memory import DialogStore
    from tests.fakes import FakeKB, FakeKP, ScriptedLLM

    return Agent(llm=ScriptedLLM(script), catalog=cat, kb=FakeKB(), kp_builder=FakeKP(tmp_path / "kp"),
                 store=DialogStore(tmp_path / "d.sqlite"), log_dir=tmp_path / "logs")


async def _run(agent, msgs):
    did, out = None, []
    for m in msgs:
        ev = [e async for e in agent.run_turn(did, m, None)]
        did = [e.data for e in ev if e.type == "done"][0]["dialog_id"]
        out.append(ev)
    return did, out


def _ans(ev):
    return [e.data for e in ev if e.type == "answer"][0]


def _steps(ev):
    return [e.data["tool"] for e in ev if e.type == "step"]


def _owner_script(code):
    return [[NEED], [NEED], [("handoff", {"reason": "уточнить конфигурацию", "code": code})], dict(PAIR_ANSWER)]


@real
@pytest.mark.parametrize("code", ["low_confidence", "not_in_catalog"])
async def test_owner_turn_two_model_handoff_is_dropped(cat, tmp_path, code):
    agent = _agent(cat, tmp_path, _owner_script(code))
    did, (ev1, ev2) = await _run(agent, [FIRST, SECOND])
    ans = _ans(ev2)
    cards = {c["offer_id"]: c for c in ans["cards"]}
    assert list(cards)[:2] == ["229556", "5066"]
    assert cards["229556"]["quantity"] == 1 and float(cards["229556"]["total"]) == pytest.approx(80818.40)
    assert cards["5066"]["quantity"] == 50 and float(cards["5066"]["total"]) == pytest.approx(384570)
    assert ans["handoff"] is False
    assert "менеджер" not in ans["text"].lower()
    assert "handoff_dropped" in _steps(ev2)
    assert agent.store.get(did)["status"] != "handoff"


@real
async def test_discount_ask_with_special_terms_handoff_stays(cat, tmp_path):
    agent = _agent(cat, tmp_path, _owner_script("low_confidence") + [
        [("handoff", {"reason": "скидка 15 %", "code": "special_terms"})],
        {"text": "Такую скидку согласует менеджер.", "cards": ["229556"], "quick_replies": [],
         "sources": ["offer:229556"], "handoff": True}])
    did, evs = await _run(agent, [FIRST, SECOND, "дайте скидку 15 % на первый вариант"])
    ans = _ans(evs[-1])
    assert ans["handoff"] is True and "handoff_dropped" not in _steps(evs[-1])
    assert agent.store.get(did)["status"] == "handoff"


@real
async def test_operator_ask_handoff_stays(cat, tmp_path):
    agent = _agent(cat, tmp_path, _owner_script("low_confidence") + [
        [("handoff", {"reason": "клиент просит менеджера", "code": "client_request"})],
        {"text": "Передал запрос менеджеру.", "cards": ["229556"], "quick_replies": [],
         "sources": ["offer:229556"], "handoff": True}])
    did, evs = await _run(agent, [FIRST, SECOND, "соедините с менеджером по первому варианту"])
    assert _ans(evs[-1])["handoff"] is True and "handoff_dropped" not in _steps(evs[-1])


@real
def test_code_decided_or_cardless_handoff_is_untouched(cat, tmp_path):
    """The rule itself: an unpriced asked row (code hand-off no_price, a specification table) and a hand-off with no
    priced card are never dropped; a model hand-off next to a priced card is."""
    from app.agent.checker import Seen
    from app.agent.tools import ToolContext

    agent = _agent(cat, tmp_path, [])
    ctx = ToolContext(catalog=cat, kb=None, kp_builder=None, store=agent.store, dialog_id="d", seen=Seen(), picks={})
    priced = [{"offer_id": "229556", "price": "80818.40", "total": "80818.40"}]
    msg = "Нужно на 50 рабочих мест Windows"
    ctx.handoff = {"code": "low_confidence"}
    assert agent._drop_model_handoff(ctx, {}, priced, "low_confidence", msg, False, False, False)
    assert not agent._drop_model_handoff(ctx, {}, [], "low_confidence", msg, False, False, False)
    assert not agent._drop_model_handoff(ctx, {}, [{"offer_id": "1", "price": None}], "low_confidence", msg,
                                         False, False, False)
    ctx.handoff = {"code": "no_price"}
    assert not agent._drop_model_handoff(ctx, {}, priced, "no_price", msg, False, False, False)
    ctx.handoff = {"code": "low_confidence"}
    ctx.list_items = [{"row": 1, "status": "no_price"}]
    assert not agent._drop_model_handoff(ctx, {}, priced, "low_confidence", msg, False, False, False)
    ctx.list_items = []
    ctx.handoff = None  # code-only hand-off (no tool call)
    assert not agent._drop_model_handoff(ctx, {"_code": "no_price"}, priced, "no_price", msg, False, False, False)
