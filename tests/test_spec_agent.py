"""Specification check, part 3: the agent turn (fakes only, no network, no model call on the code path).
The client texts are made up."""
import json

import pytest

from app.agent.loop import Agent
from app.agent.memory import DialogStore
from app.agent.notify import TelegramNotifier
from tests.fakes import FakeCatalog, FakeKB, FakeKP, ScriptedLLM

LIST4 = "Добрый день, нужно КП на:\nKL4863RAQFS - 50 шт\nLBW-PACK-50 на 30 пользователей\nXYZ-99999-ZZ 3 шт\nR7-PRO-1 10 шт"


def make_agent(tmp_path, script=None):
    llm = ScriptedLLM(list(script or []))
    agent = Agent(llm=llm, catalog=FakeCatalog(), kb=FakeKB(), kp_builder=FakeKP(tmp_path / "kp"),
                  store=DialogStore(tmp_path / "d.sqlite"), log_dir=tmp_path / "logs",
                  notifier=TelegramNotifier(None, None))
    return agent, llm


async def run(agent, msg, did=None):
    ev = [e async for e in agent.run_turn(did, msg, None)]
    ans = [e.data for e in ev if e.type == "answer"][0]
    done = [e.data for e in ev if e.type == "done"][0]
    return ans, done


@pytest.fixture
def speed_on(monkeypatch):
    monkeypatch.setenv("PREFETCH", "1")
    monkeypatch.setenv("FAST_PATHS", "1")


async def test_list_gives_one_table_with_no_model_call(tmp_path, speed_on):
    agent, llm = make_agent(tmp_path)
    ans, done = await run(agent, LIST4)
    assert done["path"] == "spec" and done["usage"]["calls"] == 0 and not llm.seen
    t = ans["spec_table"]
    assert [r["status"] for r in t["rows"]] == ["exact", "exact", "not_found", "no_price"]
    assert t["exact_total"] == "213318.40"  # 2650 × 50 + 80818.40 (pack of 50 for 30 users)
    assert t["rows"][1]["note"] == "пакет на 50, с запасом"
    assert ans["text"].startswith("Сверил 4 позиции: точно 2")
    assert "Сделать КП на точные позиции" in ans["quick_replies"]
    assert ans["cards"] == [] and ans["handoff"] is False
    slots = agent.store.get(done["dialog_id"])["slots"]
    assert len(slots["spec"]["rows"]) == 4 and "нужно КП" in slots["spec"]["free"]


async def test_kp_on_exact_rows_and_the_rest_to_the_manager(tmp_path, speed_on):
    agent, llm = make_agent(tmp_path)
    _, d1 = await run(agent, LIST4)
    did = d1["dialog_id"]
    ans, done = await run(agent, "Сделать КП на точные позиции", did)
    assert done["usage"]["calls"] == 0 and not llm.seen
    assert ans["kp_url"]
    call = agent.kp_builder.calls[-1]
    assert [i["offer_id"] for i in call["items"]] == ["1002", "2002"]
    assert float(sum(i["total"] for i in call["items"])) == pytest.approx(213318.40)
    assert ans["handoff"] is True and ans["handoff_code"] == "low_confidence"
    row = agent.store.get(did)
    assert "Не вошли в КП" in (row.get("handoff_summary") or "")
    assert "XYZ-99999-ZZ" in row["handoff_summary"] and "нужно КП" in row["handoff_summary"]


async def test_only_no_price_rows_left_gives_no_price_code(tmp_path, speed_on):
    agent, _ = make_agent(tmp_path)
    _, d1 = await run(agent, "KL4863RAQFS 50 шт\nR7-PRO-1 10 шт")
    ans, _ = await run(agent, "да, КП", d1["dialog_id"])
    assert ans["kp_url"] and ans["handoff_code"] == "no_price"


async def test_list_with_kp_ask_and_requisites_in_one_message(tmp_path, speed_on):
    agent, llm = make_agent(tmp_path)
    msg = ("Сделайте КП, пожалуйста:\nKL4863RAQFS 50 шт\nLBW-PACK-50 1 шт\n"
           "ООО «Ромашка», ИНН 7704123450, КПП 770401001")
    ans, done = await run(agent, msg)
    assert done["usage"]["calls"] == 0 and not llm.seen
    assert ans["kp_url"] and len(agent.kp_builder.calls[-1]["items"]) == 2
    from app.api import kp_customer
    c = kp_customer.get_customer(agent.store, done["dialog_id"])
    assert c and c["inn"] == "7704123450"
    stored = json.dumps(agent.store.get(done["dialog_id"])["slots"], ensure_ascii=False)
    assert "7704123450" not in stored


async def test_edits_by_code(tmp_path, speed_on):
    agent, llm = make_agent(tmp_path)
    _, d1 = await run(agent, LIST4)
    did = d1["dialog_id"]
    ans, done = await run(agent, "уберите третью позицию", did)
    assert done["path"] == "spec_edit" and [r["status"] for r in ans["spec_table"]["rows"]] == ["exact", "exact",
                                                                                                    "no_price"]
    ans, _ = await run(agent, "добавьте ещё 10 шт KL4863RAQFS", did)
    r1 = ans["spec_table"]["rows"][0]
    assert r1["quantity"] == 60 and r1["total"] == "159000"
    ans, _ = await run(agent, "в позиции 1 поставьте 70 шт", did)
    assert ans["spec_table"]["rows"][0]["quantity"] == 70
    ans, _ = await run(agent, "добавьте MD-ENT-50 1 шт", did)
    assert len(ans["spec_table"]["rows"]) == 4 and ans["spec_table"]["rows"][3]["status"] == "exact"
    assert not llm.seen


async def test_clarify_one_question_then_the_row_moves(tmp_path, speed_on):
    agent, llm = make_agent(tmp_path)
    _, d1 = await run(agent, "KL4863RAQF* 50 шт\nLBW-PACK-50 1 шт")  # the wildcard holds a new and a renewal offer
    did = d1["dialog_id"]
    st = agent.store.get(did)["slots"]["spec"]
    assert st["rows"][0]["status"] == "check"
    ans, _ = await run(agent, "Уточнить позиции «проверьте»", did)
    assert ans["text"].count("?") == 1 and "Позиция 1" in ans["text"]
    ans, done = await run(agent, "продление", did)
    assert done["path"] == "spec_answer"
    r = ans["spec_table"]["rows"][0]
    assert r["status"] == "exact" and r["offer_id"] == "1003"
    assert not llm.seen


async def test_free_question_goes_to_the_model_with_the_table(tmp_path, speed_on):
    script = [{"text": "Да, Kaspersky российский вендор.", "cards": [], "quick_replies": [], "sources": [],
               "handoff": False}]
    agent, llm = make_agent(tmp_path, script)
    _, d1 = await run(agent, LIST4)
    await run(agent, "а у вас есть отсрочка платежа для юрлиц?", d1["dialog_id"])
    if llm.seen:
        blob = json.dumps(llm.seen[0], ensure_ascii=False)
        assert "Клиент прислал список позиций" in blob


async def test_operator_summary_holds_the_list(tmp_path, speed_on):
    agent, _ = make_agent(tmp_path)
    _, d1 = await run(agent, LIST4)
    did = d1["dialog_id"]
    ans, _ = await run(agent, "Позвать оператора", did)
    assert ans["handoff"] is True
    assert "Сверил 4 позиции" in agent.store.get(did)["handoff_summary"]
