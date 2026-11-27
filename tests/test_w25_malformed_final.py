"""Wave 25: malformed final messages of the model (replay of the 495 first requests, group E: 13 empty contents,
6 parse failures with «Extra data»), and tool calls with an empty function name (HTTP 400 on the next call).
Scripted model, fake catalog. Client phrases are paraphrases, not real client chats."""
from __future__ import annotations

import json

from app.agent.checker import parse_final
from app.agent.llm import LLMResponse, ToolCall, Usage
from app.agent.loop import Agent
from app.agent.memory import DialogStore
from tests.fakes import FakeCatalog, FakeKB, FakeKP, ScriptedLLM, tool

GOOD = {"text": "Сколько рабочих мест нужно защитить?", "cards": [], "quick_replies": [], "sources": [],
        "handoff": False}
OTHER = {"text": "На какой срок нужна лицензия?", "cards": [], "quick_replies": [], "sources": [], "handoff": False}


def _js(d: dict) -> str:
    return json.dumps(d, ensure_ascii=False)


# ------------------------------------------------------------------ parse_final


def test_two_equal_objects_give_one():
    ans, err = parse_final("\n\n" + _js(GOOD) + "\n" + _js(GOOD))
    assert err is None and ans["text"] == GOOD["text"]


def test_two_different_objects_give_the_last_answer():
    ans, err = parse_final(_js(GOOD) + "\n" + _js(OTHER))
    assert err is None and ans["text"] == OTHER["text"]


def test_tool_call_shaped_object_is_ignored():
    raw = _js(GOOD) + "\n" + _js({"name": "catalog_search", "arguments": {"query": "антивирус"}})
    ans, err = parse_final(raw)
    assert err is None and ans["text"] == GOOD["text"]


def test_object_in_code_fence_with_preface():
    ans, err = parse_final("Вот ответ:\n```json\n" + _js(GOOD) + "\n```\nГотово.")
    assert err is None and ans["text"] == GOOD["text"]


def test_trailing_extra_brace_is_tolerated():
    """The log of r-102952 showed one complete answer object and one extra «}» after it."""
    ans, err = parse_final("\n\n" + _js(GOOD) + "}")
    assert err is None and ans["text"] == GOOD["text"]


def test_placeholder_text_with_no_object_keeps_the_old_error():
    ans, err = parse_final("Цена {{price:1002}} за лицензию, а {{total:1002}} всего")
    assert ans is None and "JSON" in err


# ------------------------------------------------------------------ the loop


def _agent(tmp_path, script):
    llm = ScriptedLLM(script)
    agent = Agent(llm=llm, catalog=FakeCatalog(), kb=FakeKB(), kp_builder=FakeKP(tmp_path / "kp"),
                  store=DialogStore(tmp_path / "d.sqlite"), log_dir=tmp_path / "logs")
    return agent, llm


def _of(events, t):
    return [e.data for e in events if e.type == t]


async def test_empty_content_gets_exactly_one_retry_of_the_same_call(tmp_path):
    agent, llm = _agent(tmp_path, [[tool("catalog_search", query="антивирус для компании")], "", GOOD])
    ev = [e async for e in agent.run_turn(None, "нужен антивирус для компании", None)]
    steps = [s["tool"] for s in _of(ev, "step")]
    assert steps.count("retry_empty") == 1
    assert "checker" not in steps
    assert len(llm.seen) == 3
    assert llm.seen[2] == llm.seen[1]  # the same messages: no empty assistant message, no retry text
    ans = _of(ev, "answer")[0]
    assert ans["text"].startswith("Сколько рабочих мест")
    assert _of(ev, "done")[0]["usage"]["calls"] == 3


async def test_empty_twice_with_a_priced_pick_gives_the_code_answer(tmp_path):
    agent, llm = _agent(tmp_path, [[tool("pick_offer", line_id="kes-std", quantity=60,
                                         slots={"license_kind": "new"})], "", ""])
    ev = [e async for e in agent.run_turn(None, "Новая", None)]
    assert len(llm.seen) == 3  # one retry only
    assert [s["tool"] for s in _of(ev, "step")].count("retry_empty") == 1
    ans = _of(ev, "answer")[0]
    assert [c["offer_id"] for c in ans["cards"]] == ["1002"] and ans["cards"][0]["total"]
    assert _of(ev, "done")[0].get("path") == "checker_code"
    assert ans["handoff"] is False
    assert "нет в каталоге" not in ans["text"].lower() and "каталоге магазина нет" not in ans["text"]


def _streaming_agent(tmp_path, script):
    from tests.fakes import StreamingScriptedLLM

    llm = StreamingScriptedLLM(script)
    agent = Agent(llm=llm, catalog=FakeCatalog(), kb=FakeKB(), kp_builder=FakeKP(tmp_path / "kp"),
                  store=DialogStore(tmp_path / "d.sqlite"), log_dir=tmp_path / "logs")
    return agent, llm


async def test_retry_call_has_reasoning_off(tmp_path):
    agent, llm = _streaming_agent(tmp_path, [[tool("catalog_search", query="антивирус")], "", GOOD])
    ev = [e async for e in agent.run_turn(None, "нужен антивирус для компании", None)]
    assert _of(ev, "answer")[0]["text"].startswith("Сколько")
    assert len(llm.kwargs) == 3
    assert llm.kwargs[2].get("reasoning") == "off"
    assert llm.kwargs[1].get("reasoning") != "off"  # the defaults of the other calls do not change


async def test_cut_message_gets_one_retry_and_the_retried_answer_is_used(tmp_path):
    cut = LLMResponse(content='{"text": "Для 50 рабочих мест подойдут', usage=Usage(100, 1500),
                      finish_reason="length")
    agent, llm = _streaming_agent(tmp_path, [[tool("catalog_search", query="антивирус")], cut, GOOD])
    ev = [e async for e in agent.run_turn(None, "нужен антивирус для компании", None)]
    assert [s["tool"] for s in _of(ev, "step")].count("retry_empty") == 1
    assert llm.kwargs[2].get("reasoning") == "off" and llm.seen[2] == llm.seen[1]
    assert _of(ev, "answer")[0]["text"].startswith("Сколько")


async def test_cut_twice_gets_no_second_retry(tmp_path):
    def cut():
        return LLMResponse(content='{"text": "Для 50 рабочих мест подойдут', usage=Usage(100, 1500),
                           finish_reason="length")
    agent, llm = _streaming_agent(tmp_path, [[tool("catalog_search", query="антивирус")], cut(), cut(), GOOD, GOOD])
    ev = [e async for e in agent.run_turn(None, "нужен антивирус для компании", None)]
    assert [s["tool"] for s in _of(ev, "step")].count("retry_empty") == 1
    assert sum(1 for k in llm.kwargs if k.get("reasoning") == "off") == 1


async def test_tool_call_with_empty_name_is_dropped_from_the_history(tmp_path):
    bad = LLMResponse(content=None, usage=Usage(100, 10), tool_calls=[
        ToolCall(id="bad1", name="", arguments={}),
        ToolCall(id="ok1", name="catalog_search", arguments={"query": "антивирус"})])
    agent, llm = _agent(tmp_path, [bad, GOOD])
    ev = [e async for e in agent.run_turn(None, "нужен антивирус для компании", None)]
    assert _of(ev, "answer")[0]["text"].startswith("Сколько")
    nxt = llm.seen[1]
    calls = [c for m in nxt if m.get("role") == "assistant" for c in (m.get("tool_calls") or [])]
    assert [c["function"]["name"] for c in calls] == ["catalog_search"]
    assert not [m for m in nxt if m.get("role") == "tool" and m.get("tool_call_id") == "bad1"]


async def test_only_tool_call_with_empty_name_counts_as_empty_content(tmp_path):
    bad = LLMResponse(content=None, usage=Usage(100, 10), tool_calls=[ToolCall(id="bad1", name="", arguments={})])
    agent, llm = _agent(tmp_path, [[tool("catalog_search", query="антивирус")], bad, GOOD])
    ev = [e async for e in agent.run_turn(None, "нужен антивирус для компании", None)]
    assert [s["tool"] for s in _of(ev, "step")].count("retry_empty") == 1
    assert llm.seen[2] == llm.seen[1]
    assert not [c for m in llm.seen[2] for c in (m.get("tool_calls") or []) if not c["function"]["name"]]
    assert _of(ev, "answer")[0]["text"].startswith("Сколько")
