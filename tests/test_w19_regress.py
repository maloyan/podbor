"""Wave 19: regressions between the stand commit 750c65a and the fix waves 16-17.
Real feed data (var/catalog.sqlite). Client phrases are paraphrases, not real client chats."""
from __future__ import annotations

from pathlib import Path

import pytest

from app.agent.tools import SEARCH_CAP_HINT

DB = Path(__file__).resolve().parent.parent / "var" / "catalog.sqlite"
real = pytest.mark.skipif(not DB.exists(), reason="needs var/catalog.sqlite")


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


@real
async def test_code_prefetch_search_is_no_rewording(cat, tmp_path, monkeypatch):
    """r-101845: the code's search of the whole message («… локальным сервером … битрикс24») shared the word
    «сервер» with the model's searches, so the model's SECOND search was refused as a third rewording."""
    monkeypatch.setenv("PREFETCH", "1")
    msg = ("нужно 50 конкурентных серверных лицензий р7-офис для юрлиц, чтобы работать с локальным сервером "
           "предприятия в битрикс24, сделаете кп?")
    agent, llm = _agent(cat, tmp_path, [
        [("catalog_search", {"query": "Р7-Офис серверная лицензия", "vendor": "Р7", "quantity": 50})],
        [("catalog_search", {"query": "Р7-Офис серверная", "quantity": 50})],
        {"text": "Уточню у менеджера.", "cards": [], "quick_replies": [], "sources": [], "handoff": False},
    ])
    events = [e async for e in agent.run_turn(None, msg, None)]
    assert [e for e in events if e.type == "answer"]
    tool_msgs = [m for seen in llm.seen for m in seen if m.get("role") == "tool"]
    assert any("Р7" in str(m.get("content")) or "r7" in str(m.get("content")).lower() for m in tool_msgs)
    assert not any(SEARCH_CAP_HINT[:40] in str(m.get("content")) for m in tool_msgs)


@real
async def test_third_model_search_is_still_capped(cat, tmp_path, monkeypatch):
    """The wave-16 cap stays for the model's own rewordings (ИТмен, ITмен)."""
    monkeypatch.setenv("PREFETCH", "1")
    agent, llm = _agent(cat, tmp_path, [
        [("catalog_search", {"query": "Инферит ИТмен"})],
        [("catalog_search", {"query": "ИТмен"})],
        [("catalog_search", {"query": "ITмен"})],
        {"text": "Такой позиции в каталоге магазина нет.", "cards": [], "quick_replies": [], "sources": [],
         "handoff": False},
    ])
    [e async for e in agent.run_turn(None, "сколько стоит инферит итмен", None)]
    last_tools = [m for m in llm.seen[-1] if m.get("role") == "tool"]
    assert SEARCH_CAP_HINT[:40] in str(last_tools[-1].get("content"))


def test_plan_text_of_the_model_is_never_the_answer():
    """r-101912 on the self-hosted Qwen: a plan in plain content with no tool call («… он уже назвал. Сначала посмотрю
    варианты линейки») went to the client as the answer."""
    from app.agent.checker import parse_final

    for plan in ["Нужно уточнить редакцию и срок, но бессрочную он уже назвал. Сначала посмотрю варианты линейки.",
                 "Нужно подобрать позицию. Проверю варианты линейки.",
                 "Вызову pick_offer для линейки CSP 5.0."]:
        ans, err = parse_final(plan)
        assert ans is None and "рассуждение" in err
    ans, err = parse_final("Сколько рабочих мест нужно защитить?")
    assert err is None and ans["text"].startswith("Сколько")


def test_local_client_drops_a_think_block_with_no_opening_tag():
    import asyncio

    from app.agent.llm import LLMClient, LLMResponse
    from app.agent.llm_local import LocalLLMClient

    async def fake_chat(self, *a, **kw):
        return LLMResponse(content="план ответа\n</think>\n{\"text\": \"Сколько ПК?\"}", tool_calls=[])

    client = LocalLLMClient.__new__(LocalLLMClient)
    orig = LLMClient.chat
    LLMClient.chat = fake_chat
    try:
        resp = asyncio.run(LocalLLMClient.chat(client, []))
    finally:
        LLMClient.chat = orig
    assert resp.content == '{"text": "Сколько ПК?"}'


@real
async def test_deadline_after_an_early_kp_answers_with_the_models_offer(cat, tmp_path, monkeypatch):
    """r-101912: the model chose 410137 × 19 but asked for the КП before the client's yes; then the model deadline hit.
    The code answers with that priced card, not with the operator text."""
    monkeypatch.setenv("PREFETCH", "1")  # as on the stand

    def deadline(_messages):
        raise TimeoutError("turn deadline")

    agent, _ = _agent(cat, tmp_path, [
        [("catalog_search", {"query": "КриптоПро CSP 5.0", "quantity": 19})],
        [("kp_draft", {"items": ["410137"]})],
        deadline,
    ])
    events = [e async for e in agent.run_turn(None, "нужно 19 бессрочных лицензий криптопро csp 5.0 на рабочие места",
                                              None)]
    ans = [e.data for e in events if e.type == "answer"][0]
    assert "410137" in [c["offer_id"] for c in ans["cards"]]
    assert [c for c in ans["cards"] if c["offer_id"] == "410137"][0]["quantity"] == 19


@real
async def test_not_in_catalog_handoff_is_refused_when_the_named_vendor_has_priced_lines(cat, tmp_path):
    """r-102713: «касперский в школу», the search found priced Kaspersky lines, the model handed off as
    not_in_catalog because the count of computers was missing. The code refuses; the model asks the count."""
    agent, llm = _agent(cat, tmp_path, [
        [("catalog_search", {"query": "касперский школа"})],
        [("handoff", {"reason": "клиент не назвал количество компьютеров", "code": "not_in_catalog"})],
        {"text": "Сколько компьютеров нужно защитить?", "cards": [], "quick_replies": [], "sources": [],
         "handoff": False},
    ])
    events = [e async for e in agent.run_turn(None, "нам нужен касперский в школу, что предложите?", None)]
    ans = [e.data for e in events if e.type == "answer"][0]
    tool_msgs = [m for m in llm.seen[-1] if m.get("role") == "tool"]
    assert "не передавай как «нет в каталоге»" in str(tool_msgs[-1].get("content"))
    assert ans["handoff"] is False and "в каталоге" not in ans["text"].split("?")[0][:20]


@real
async def test_not_in_catalog_handoff_stays_for_an_absent_product_word(cat, tmp_path):
    from app.agent.tools import named_priced_lines
    from tests.test_w16_absence import _ctx

    ctx = _ctx(cat, tmp_path, "сколько стоит kaspersky quantum shield")
    ctx.seen.line_ids.add("kaspersky/kaspersky-endpoint-security-для-бизнеса-расширенный")
    assert named_priced_lines(ctx) == []
    ctx2 = _ctx(cat, tmp_path, "нам нужен касперский в школу")
    ctx2.seen.line_ids.add("kaspersky/kaspersky-endpoint-security-для-бизнеса-расширенный")
    assert named_priced_lines(ctx2)


@real
def test_deadline_code_answer_keeps_only_the_named_vendor(cat, tmp_path):
    """r-101845: «Р7-Офис» and the deadline code answer showed Dr.Web cards of a need search: they go."""
    from tests.test_w16_absence import _agent as plain_agent

    agent = plain_agent(cat, tmp_path)
    ans = {"text": "x", "cards": ["4986", "229556"]}
    assert agent._named_vendor_only(ans, "нужно 50 серверных лицензий р7-офис для юрлиц") is None
    kasp = {"text": "x", "cards": ["340507"]}
    assert agent._named_vendor_only(kasp, "счёт на касперского на 5 компьютеров") == kasp
    csp = {"text": "x", "cards": ["458217"]}
    assert agent._named_vendor_only(csp, "крипто про ксп для астра линукс") == csp


@real
def test_priced_card_of_the_named_line_is_never_a_substitute(cat, tmp_path):
    """r-102928 class: the client names КриптоПро CSP for Astra Linux in Cyrillic and adds a word the feed does not
    hold; the priced card of the line the search returned (458217) stays, with an empty reason line too."""
    from tests.test_w16_absence import _agent as plain_agent
    from tests.test_w16_absence import _ctx

    agent = plain_agent(cat, tmp_path)
    did = agent.store.create()
    text = "сколько стоит крипто про ксп для астра линукс, модуль zorbix тоже нужен"
    ctx = _ctx(cat, tmp_path, text)
    name = "КриптоПро CSP для Astra Linux SE, лицензия СКЗИ КриптоПро CSP версии 5.0"
    ctx.seen.add_words(name)
    ctx.seen.line_ids.add("kripto-pro/csp-для-astra-linux-se")
    assert agent._missing_words(text, ctx) == ["zorbix"]
    card = {"offer_id": "458217", "name": name, "why": "", "price": "7500"}
    assert agent._bad_substitutes(text, ctx, [card], did) == set()
    # the same card when no tool of the dialog returned its line is still a stand-in
    ctx2 = _ctx(cat, tmp_path, text)
    ctx2.seen.add_words(name)
    assert agent._bad_substitutes(text, ctx2, [card], did) == {"458217"}
