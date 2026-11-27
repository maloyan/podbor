"""Wave 23: the need guard in _finish. The owner's scenario failed on the stand path: the slot answer turn hit the model
deadline after two catalog_search calls and the deadline code wrote «Такого продукта в каталоге нет» + a hand-off.
Real feed data (var/catalog.sqlite). Client phrases are paraphrases, not real client chats."""
from __future__ import annotations

from pathlib import Path

import pytest

DB = Path(__file__).resolve().parent.parent / "var" / "catalog.sqlite"
real = pytest.mark.skipif(not DB.exists(), reason="needs var/catalog.sqlite")

FIRST = "не знаю, что нужно, но хотим защитить почту и файлы на 50 сотрудников"
SECOND = "Нужно на 50. У нас 50 рабочих станций Windows, 1 почтовый сервер, 1 файловый сервер."
SEARCHES = [
    [("catalog_search", {"query": "У нас 50 рабочих станций Windows"})],
    [("catalog_search", {"query": "антивирус для организации", "category_ids": [650, 687], "quantity": 52})],
]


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


async def _turns(agent, second):
    events = [e async for e in agent.run_turn(None, FIRST, None)]
    ans = [e.data for e in events if e.type == "answer"][0]
    assert not ans["cards"] and "?" in ans["text"]
    did = [e.data for e in events if e.type == "done"][0]["dialog_id"]
    events = [e async for e in agent.run_turn(did, second, None)]
    return [e.data for e in events if e.type == "answer"][0], agent.store.get(did)


def _first_turn():
    return [[("need_variants", {"category_ids": [650, 687, 3656], "quantity": 50})]]


def _assert_pair(ans, row):
    cards = {c["offer_id"]: c for c in ans["cards"]}
    assert [c["offer_id"] for c in ans["cards"]][:2] == ["229556", "5066"], ans
    assert cards["229556"]["quantity"] == 1 and float(cards["229556"]["total"]) == pytest.approx(80818.40)
    assert cards["5066"]["quantity"] == 50 and float(cards["5066"]["total"]) == pytest.approx(384570)
    assert ans["handoff"] is False and "нет в каталоге" not in ans["text"].lower()
    assert "каталоге магазина нет" not in ans["text"]
    assert row["status"] != "handoff"


def _deadline(messages):
    raise TimeoutError("model call timeout")


def _http_error(messages):
    from app.agent.llm import LLMError

    raise LLMError("HTTP 500: upstream error")


@real
async def test_deadline_after_two_searches_gets_the_code_pair(cat, tmp_path):
    agent = _agent(cat, tmp_path, _first_turn() + SEARCHES + [_deadline, _deadline])
    _assert_pair(*await _turns(agent, SECOND))


@real
async def test_model_error_gets_the_code_pair(cat, tmp_path):
    agent = _agent(cat, tmp_path, _first_turn() + [_http_error] * 6)
    _assert_pair(*await _turns(agent, SECOND))


@real
async def test_model_not_in_catalog_handoff_is_refused(cat, tmp_path):
    absent = {"text": "Такого продукта в каталоге нет, передал менеджеру.", "cards": [], "quick_replies": [],
              "sources": [], "handoff": True}
    agent = _agent(cat, tmp_path, _first_turn() + SEARCHES + [
        [("handoff", {"reason": "нет в каталоге", "code": "not_in_catalog", "summary": "защита почты, 50"})],
        absent, absent, absent])
    _assert_pair(*await _turns(agent, SECOND))


@real
async def test_no_priced_pair_keeps_the_old_behaviour(cat, tmp_path, monkeypatch):
    import app.agent.tools as tools

    def no_pair(a, ctx):
        return {"variants": []}, "0 вариантов"

    monkeypatch.setattr(tools, "_need_variants", no_pair)
    agent = _agent(cat, tmp_path, _first_turn() + SEARCHES + [_deadline, _deadline])
    ans, _ = await _turns(agent, SECOND)
    assert not ans["cards"], ans


@real
async def test_operator_ask_keeps_the_handoff(cat, tmp_path):
    agent = _agent(cat, tmp_path, _first_turn() + [_deadline, _deadline])
    ans, row = await _turns(agent, "позовите оператора, пожалуйста, нас 50 рабочих станций")
    assert not ans["cards"] and ans["handoff"] is True, ans


def test_seat_count():
    from app.agent.loop import seat_count

    assert seat_count(SECOND) == 50
    assert seat_count("1 почтовый сервер, 1 файловый сервер") is None
    assert seat_count("лицензия на 1 год") is None
    assert seat_count("30 пользователей") == 30
