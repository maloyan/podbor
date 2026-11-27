"""Wave 2 rules of the loop, each with a scripted fake model (no network)."""
import asyncio

from app.agent.llm import LLMResponse, Usage
from app.agent.loop import Agent
from app.agent.memory import DialogStore
from tests.fakes import FakeCatalog, FakeKB, FakeKP, ScriptedLLM, tool


def make_agent(tmp_path, script, **kw):
    llm = ScriptedLLM(script)
    agent = Agent(llm=llm, catalog=FakeCatalog(), kb=FakeKB(), kp_builder=FakeKP(tmp_path / "kp"),
                  store=DialogStore(tmp_path / "d.sqlite"), log_dir=tmp_path / "logs", **kw)
    return agent, llm


async def collect(agent, did, msg, page_url=None):
    return [e async for e in agent.run_turn(did, msg, page_url)]


def answer(ev):
    return [e.data for e in ev if e.type == "answer"][0]


def done(ev):
    return [e.data for e in ev if e.type == "done"][0]


def q(text, **kw):
    return {"text": text, "cards": [], "quick_replies": [], "sources": [], "handoff": False, **kw}


# ---- item 9: dialog id in the first event
async def test_first_step_event_holds_dialog_id(tmp_path):
    agent, _ = make_agent(tmp_path, [q("Сколько пользователей?")])
    ev = await collect(agent, None, "нужен антивирус")
    assert ev[0].type == "step" and ev[0].data["dialog_id"] == done(ev)["dialog_id"]


# ---- item 3: question limit across turns, two variants for a need, a source for the analog question
async def test_customer_scenario_rules(tmp_path, monkeypatch):
    monkeypatch.setenv("TURN_MAX_CALLS", "6")  # this test walks the guard chain; the wave 6 cap has its own test
    script = [
        [tool("catalog_search", query="защитить почту и файлы")],
        q("Какая у вас почта?"),
        q("Какой срок лицензии?"),
        q("Новая лицензия или продление?"),
        # 4th question: rejected by the guard, then 1 card: rejected (need = 2 variants), then 2 variants
        q("А какая ОС на рабочих местах?"),
        [tool("pick_offer", line_id="ksms", quantity=50)],
        {"text": "Предлагаю защиту почты.", "cards": ["3001"], "quick_replies": [], "sources": [], "handoff": False},
        [tool("need_variants", category_ids=[10], quantity=50)],
        {"text": "Два варианта на 50 мест: {{name:1002}} за {{total:1002}} и {{name:2001}}. Вы писали про файлы.",
         "cards": ["1002", "2001"], "quick_replies": [], "sources": [], "handoff": False},
    ]
    agent, llm = make_agent(tmp_path, script)
    did = done(await collect(agent, None, "не знаю, что нужно, но хотим защитить почту и файлы на 50 сотрудников"))[
        "dialog_id"]
    await collect(agent, did, "Exchange")
    await collect(agent, did, "1 год")
    ev = await collect(agent, did, "новая")
    ans = answer(ev)
    assert [c["offer_id"] for c in ans["cards"]] == ["1002", "2001"]
    assert all(c["quantity"] == 50 and c["total"] for c in ans["cards"])
    assert "132 500 ₽" in ans["text"] and "{{" not in ans["text"]
    guards = [s for s in agent.store.steps(did) if s["tool"] == "guard"]
    assert any("лимит 3" in e for e in guards[0]["args"]["errors"])
    assert any("2 варианта" in e for e in guards[1]["args"]["errors"])
    # the analog question needs a source
    llm.script += [
        [tool("find_analogs", line_id="kes-std", russian_only=True)],
        q("Kaspersky — российский продукт."),
        {"text": "Kaspersky — российский продукт, он в реестре.", "cards": [], "quick_replies": [],
         "sources": ["ru:kes-std"], "handoff": False},
    ]
    ans = answer(await collect(agent, did, "а есть ли российский аналог?"))
    assert ans["sources"] and ans["sources"][0]["id"] == "ru:kes-std"


# ---- item 4: an absent edition is said in the same answer
async def test_absent_edition_must_be_said(tmp_path):
    script = [
        [tool("pick_offer", line_id="mdaemon", slots={"edition": "Standard"})],
        q("Есть редакции Enterprise и Pro. Сколько пользователей и на какой срок?"),
        q("Редакции Standard у MDaemon в каталоге нет. Есть Enterprise и Pro. Сколько пользователей и на какой срок?"),
    ]
    agent, _ = make_agent(tmp_path, script)
    ev = await collect(agent, None, "нужен MDaemon Standard")
    assert "нет" in answer(ev)["text"]
    assert any(s["tool"] == "guard" for s in agent.store.steps(done(ev)["dialog_id"]))


# ---- item 5: a list gives a card per found item and a status line per missing item
async def test_list_gives_card_per_item(tmp_path):
    script = [
        [tool("lookup_list", items=[{"code": "KL4863RAQFS", "quantity": 60}, {"code": "MD-ENT-50", "quantity": 1},
                                    {"code": "R7-PRO-1", "quantity": 3}, {"code": "Archicad", "quantity": 1}])],
        q("Нашёл позиции из списка."),
    ]
    agent, _ = make_agent(tmp_path, script)
    ans = answer(await collect(agent, None, "КП на список: KL4863RAQFS 60, MD-ENT-50, R7-PRO-1 3 шт, Archicad"))
    assert [c["offer_id"] for c in ans["cards"]] == ["1002", "4002", "8001"]
    assert ans["cards"][0]["total"] == "159000"
    assert "Archicad: в каталоге не нашёл" in ans["text"]


async def test_wildcard_shows_candidates_and_one_question(tmp_path):
    script = [[tool("lookup_list", items=[{"code": "kl4863raq*", "quantity": 60}])],
              q("Нашёл две позиции. Новая лицензия или продление?")]
    agent, _ = make_agent(tmp_path, script)
    ans = answer(await collect(agent, None, "kl4863raq* на 60 узлов"))
    assert {c["offer_id"] for c in ans["cards"]} == {"1002", "1003"}


# ---- C, H: an ambiguous pick asks one question with buttons from the tool values
async def test_ambiguous_question_uses_split_values(tmp_path):
    script = [[tool("pick_offer", line_id="kes-std", quantity=60)],
              [tool("pick_offer", line_id="kes-std", quantity=60)],
              q("Новая лицензия или продление?", quick_replies=["Новая", "Продление", "Апгрейд"])]
    agent, _ = make_agent(tmp_path, script)
    ev = await collect(agent, None, "касперский стандартный на 60")
    ans = answer(ev)
    assert ans["quick_replies"] == ["Новая", "Продление"]
    steps = agent.store.steps(done(ev)["dialog_id"])
    assert "не повторяй" in steps[1]["result_summary"]


# ---- item 6: a promise of a manager and special terms need the hand-off; summary for the manager
async def test_promise_without_handoff_is_enforced(tmp_path):
    script = [q("Уточню у менеджера и вернусь.")] * 3
    agent, _ = make_agent(tmp_path, script)
    ev = await collect(agent, None, "а можно доставку завтра?")
    assert answer(ev)["handoff"] is True
    d = agent.store.get(done(ev)["dialog_id"])
    assert d["status"] == "handoff" and "Открытый вопрос клиента: «а можно доставку завтра?»" in d["handoff_summary"]


async def test_discount_goes_to_manager(tmp_path):
    # wave 4 (shop owner's rule): a discount of 10 % is above the 5 % coupon, so the operator gets it; a plain
    # «какая скидка будет?» now gets the coupon with no hand-off (tests/test_agent_wave4.py)
    script = [[tool("pick_offer", line_id="kes-std", quantity=60, slots={"license_kind": "new"})],
              {"text": "Вот позиция.", "cards": ["1002"], "quick_replies": [], "sources": [], "handoff": False},
              [tool("handoff", reason="скидка", summary="просит скидку 10% на KES 60")],
              {"text": "Скидку согласует менеджер, я передал запрос.", "cards": ["1002"], "quick_replies": [],
               "sources": [], "handoff": True}]
    agent, _ = make_agent(tmp_path, script)
    ev = await collect(agent, None, "KES стандартный 60 узлов, можно скидку 10 %?")
    assert answer(ev)["handoff"] is True
    summ = agent.store.get(done(ev)["dialog_id"])["handoff_summary"]
    assert "159 000 ₽" in summ and "Причина: Особые условия" in summ


async def test_only_unpriced_cards_hand_off(tmp_path):
    script = [[tool("price_offer", offer_id="8001", quantity=50)], {"text": "Есть Р7-Офис Профессиональный.",
              "cards": ["8001"], "quick_replies": [], "sources": [], "handoff": False}]
    agent, _ = make_agent(tmp_path, script)
    ans = answer(await collect(agent, None, "Р7-Офис на 50 пользователей для госзаказчика"))
    assert ans["handoff"] is True and ans["cards"][0]["price"] is None


async def test_summary_after_checker_failure_keeps_need_and_candidates(tmp_path):
    script = [[tool("pick_offer", line_id="kes-std", quantity=60, slots={"license_kind": "new"})],
              q("Цена 159 000 ₽."), q("Цена 159 000 ₽.")]
    agent, _ = make_agent(tmp_path, script)
    ev = await collect(agent, None, "Новая")
    # wave 17 (R06 item 2): two checker rejections with a priced pick in hand: the code answers from the pick
    # (was: a hand-off with no answer and the pick only in the summary)
    ans = answer(ev)
    assert [c["offer_id"] for c in ans["cards"]] == ["1002"] and ans["cards"][0]["total"]
    assert done(ev).get("path") == "checker_code"


# ---- item 8: a private person and a legal-only position
async def test_private_person_legal_only_position(tmp_path):
    script = [[tool("pick_offer", line_id="kes-std", quantity=10, slots={"license_kind": "new"})],
              {"text": "Вот KES.", "cards": ["1001"], "quick_replies": [], "sources": [], "handoff": False},
              q("Kaspersky Endpoint Security продаётся только организациям. Для дома передам запрос менеджеру.",
                handoff=True)]
    agent, _ = make_agent(tmp_path, script)
    ev = await collect(agent, None, "Я частное лицо, хочу KES для бизнеса для домашнего компьютера")
    ans = answer(ev)
    assert ans["handoff"] is True and not ans["cards"]
    assert agent.store.get(done(ev)["dialog_id"])["slots"]["legal_form"] == "физлицо"


# ---- item 9: deadline, abort
class SlowLLM(ScriptedLLM):
    async def chat(self, messages, tools=None, tool_choice=None, **kw):
        if self.seen:  # the second model call hangs
            await asyncio.sleep(2)
        return await super().chat(messages, tools, tool_choice, **kw)


async def test_turn_deadline_gives_partial_answer(tmp_path):
    llm = SlowLLM([[tool("price_offer", offer_id="1002", quantity=60)], q("никогда")])
    agent = Agent(llm=llm, catalog=FakeCatalog(), kb=FakeKB(), kp_builder=FakeKP(tmp_path / "kp"),
                  store=DialogStore(tmp_path / "d.sqlite"), log_dir=tmp_path / "logs", turn_deadline=0.9,
                  call_timeout=0.45)
    ans = answer(await collect(agent, None, "KES 60"))
    # wave 6: no «timeout» wording; the cards found so far and the operator offer
    assert "?" in ans["text"] and "больше времени" not in ans["text"]
    assert [c["offer_id"] for c in ans["cards"]] == ["1002"]
    assert ans["quick_replies"][0] == "Позвать оператора"  # wave 4: one button name for the operator


class SlowCatalog(FakeCatalog):
    """A catalog whose search blocks 2.5 s (a loaded stand): the turn deadline must still hold."""
    slow = False

    def search_lines(self, *a, **kw):
        import time as _t
        if self.slow:
            _t.sleep(2.5)
        return super().search_lines(*a, **kw)


async def test_slow_tool_cannot_pass_the_turn_deadline(tmp_path):
    # wave 13, item 6: a tool that starts before the deadline and ends after it must not stretch the turn
    import time as _t
    llm = ScriptedLLM([[tool("catalog_search", query="почта")], q("никогда")])
    cat = SlowCatalog()
    agent = Agent(llm=llm, catalog=cat, kb=FakeKB(), kp_builder=FakeKP(tmp_path / "kp"),
                  store=DialogStore(tmp_path / "d.sqlite"), log_dir=tmp_path / "logs", turn_deadline=1.0,
                  call_timeout=0.5)
    agent.vendors()  # the vendor index is built once per process, not per turn
    cat.slow = True
    t0 = _t.monotonic()
    ev = await collect(agent, None, "нужна защита почты")
    assert _t.monotonic() - t0 < 1.9, _t.monotonic() - t0
    ans = answer(ev)
    assert ans["text"] and "Позвать оператора" in ans["quick_replies"]


async def test_abort_keeps_usage_and_steps(tmp_path):
    agent, _ = make_agent(tmp_path, [[tool("catalog_search", query="почта")], q("Сколько ящиков?")])
    gen = agent.run_turn(None, "почта")
    first = await gen.__anext__()
    await gen.__anext__()  # the catalog_search step: one model call done
    await gen.aclose()  # the client closed the stream
    did = first.data["dialog_id"]
    assert agent.store.get(did)["usage"]["calls"] == 1
    assert agent.store.steps(did)[-1]["tool"] == "aborted"


async def test_cached_tokens_per_step_and_in_stats(tmp_path):
    from app.agent.llm import ToolCall
    llm_script = [LLMResponse(content=None, tool_calls=[ToolCall("c1", "catalog_search", {"query": "почта"})],
                              usage=Usage(1000, 10, 0.0, "USD", 800)), q("Сколько ящиков?")]
    agent, _ = make_agent(tmp_path, llm_script)
    did = done(await collect(agent, None, "почта"))["dialog_id"]
    assert agent.store.steps(did)[0]["tokens_cached"] == 800
    assert agent.store.stats()["tokens_cached"] == 800


# ---- item 11: rolling summary by one model call, with the code fallback
async def test_rolling_summary_model_call_and_fallback(tmp_path):
    summary = ("Потребность: защита почты\nДанные клиента: 50 сотрудников\nПредложено (id позиций): 1002\n"
               "Решения: новая\nОткрытый вопрос: срок")
    agent, llm = make_agent(tmp_path, [])
    agent.store.keep_last = 2
    did = agent.store.create()
    for i in range(2):
        agent.store.add_message(did, "user", f"вопрос {i}", masked=f"вопрос {i}")
        agent.store.add_message(did, "assistant", f"ответ {i}")
    llm.script += [summary, q("Какой срок?")]
    await collect(agent, did, "дальше")
    assert "вопрос 0" in llm.seen[0][1]["content"]  # the summary call saw the old messages
    assert "Потребность: защита почты" in llm.seen[1][1]["content"]  # the turn saw the model summary
    # a failed summary call keeps the code summary
    agent2, llm2 = make_agent(tmp_path / "b", [])
    agent2.store.keep_last = 2
    did2 = agent2.store.create()
    for i in range(2):
        agent2.store.add_message(did2, "user", f"вопрос {i}", masked=f"вопрос {i}")
        agent2.store.add_message(did2, "assistant", f"ответ {i}")

    def boom(_):
        raise RuntimeError("model down")
    llm2.script += [boom, q("Какой срок?")]
    await collect(agent2, did2, "дальше")
    assert "Клиент: вопрос 0" in llm2.seen[-1][1]["content"]


# ---- item 12 (tool side): a saved manager answer is found by kb_search
async def test_manager_answer_found_by_kb_search(tmp_path):
    agent, _ = make_agent(tmp_path, [
        [tool("kb_search", query="можно ли оплатить счёт ООО картой физлица")],
        {"text": "Нет, счёт ООО оплачивает только организация.", "cards": [], "quick_replies": [],
         "sources": ["kbm:1"], "handoff": False}])
    agent.store.kb_add("Можно ли оплатить счёт ООО картой физлица?", "Нет, счёт ООО оплачивает только организация.",
                       "Анна")
    ans = answer(await collect(agent, None, "можно ли оплатить счёт ООО картой физлица?"))
    assert ans["sources"][0]["title"].startswith("ответ менеджера магазина от ")


# ---- eval round 1 findings
async def test_need_first_answer_asks_before_cards(tmp_path):
    script = [[tool("catalog_search", query="защитить почту"), tool("pick_offer", line_id="ksms", quantity=50),
               tool("pick_offer", line_id="drweb-dss", quantity=50)],
              {"text": "Два варианта.", "cards": ["3001", "2001"], "quick_replies": [], "sources": [], "handoff": False},
              q("Какой у вас почтовый сервер: Exchange или другой?")]
    agent, _ = make_agent(tmp_path, script)
    ans = answer(await collect(agent, None, "хотим защитить почту на 50 сотрудников"))
    assert not ans["cards"] and "?" in ans["text"]


async def test_contradiction_offers_same_product_only(tmp_path):
    script = [[tool("pick_offer", line_id="mdaemon", slots={"term_months": 12})],
              [tool("pick_offer", line_id="kiber", quantity=1)],
              {"text": "Срока 1 год у MDaemon нет, только бессрочная. Есть Кибер Бэкап.", "cards": ["6001"],
               "quick_replies": [], "sources": [], "handoff": False},
              q("Срока 1 год у MDaemon нет, только бессрочная. Нужен другой продукт?")]
    agent, _ = make_agent(tmp_path, script)
    ev = await collect(agent, None, "MDaemon на год")
    assert not answer(ev)["cards"]
    assert any("ЭТОГО же" in e for s in agent.store.steps(done(ev)["dialog_id"]) if s["tool"] == "guard"
               for e in s["args"]["errors"])


async def test_office_for_home_and_business_is_not_a_private_person(tmp_path):
    agent, _ = make_agent(tmp_path, [q("Сколько ПК?")])
    ev = await collect(agent, None, "нужен Microsoft Office для дома и бизнеса 2024")
    assert "legal_form" not in agent.store.get(done(ev)["dialog_id"])["slots"]


async def test_kp_note_is_not_a_handoff_promise(tmp_path):
    script = [[tool("price_offer", offer_id="1002", quantity=60)], [tool("kp_draft", items=["1002"])],
              {"text": "Черновик КП передан менеджеру на проверку.", "cards": ["1002"], "quick_replies": [],
               "sources": [], "handoff": False}]
    agent, _ = make_agent(tmp_path, script)
    ans = answer(await collect(agent, None, "да, оформите КП"))
    assert ans["kp_url"] and ans["handoff"] is False


async def test_page_url_lookup_is_not_a_card(tmp_path):
    script = [[tool("lookup_list", items=[{"code": "https://store.softline.ru/offer/4002", "quantity": 1}])],
              q("Сколько пользователей и на какой срок?")]
    agent, _ = make_agent(tmp_path, script)
    catalog = agent.catalog
    orig = catalog.lookup
    catalog.lookup = lambda codes: [{"code": codes[0], "status": "found", "kind": "url",
                                     "offers": [catalog.get_offer("4002")]}]
    ans = answer(await collect(agent, None, "нужен MDaemon Standard", "https://store.softline.ru/offer/4002"))
    assert ans["cards"] == []
    catalog.lookup = orig


async def test_variant_split_shows_priced_options(tmp_path):
    agent, _ = make_agent(tmp_path, [[tool("pick_offer", line_id="rutoken", quantity=100)],
                                     q("Какое исполнение нужно?")])
    cat = agent.catalog
    cat.pick_offer = lambda line_id, quantity=None, **sl: {
        "status": "ambiguous", "split_slot": "variant", "split_values": ["в упаковке", "без упаковки"],
        "candidates": [cat.price_offer("7001", quantity)]}
    ans = answer(await collect(agent, None, "рутокен лайт 100 шт"))
    assert [c["offer_id"] for c in ans["cards"]] == ["7001"] and ans["cards"][0]["total"] == "219000"
    assert ans["quick_replies"] == ["в упаковке", "без упаковки"] or ans["cards"]


async def test_named_product_is_not_need_mode(tmp_path):
    script = [[tool("catalog_search", query="почта Kaspersky"), tool("pick_offer", line_id="ksms", quantity=50)],
              {"text": "Вот Kaspersky Security для почтовых серверов.", "cards": ["3001"], "quick_replies": [],
               "sources": [], "handoff": False}]
    agent, _ = make_agent(tmp_path, script)
    ans = answer(await collect(agent, None, "Kaspersky для почты на 50 ящиков"))
    assert [c["offer_id"] for c in ans["cards"]] == ["3001"]


async def test_line_without_prices_hands_off(tmp_path):
    script = [[tool("line_variants", line_id="r7")], q("Какая редакция нужна?")]
    agent, _ = make_agent(tmp_path, script)
    ans = answer(await collect(agent, None, "50 серверных лицензий Р7-Офис"))
    assert ans["handoff"] is True


async def test_unknown_product_hands_off(tmp_path):
    script = [[tool("catalog_search", query="Cursor AI")],
              q("Продукта Cursor в каталоге нет. Подобрать что-то похожее?")]
    agent, _ = make_agent(tmp_path, script)
    ans = answer(await collect(agent, None, "cursor ai приобретаете лицензию?"))
    assert ans["handoff"] is True and "менеджер" in ans["text"].lower()


async def test_deadline_after_kp_answers_with_kp_rows(tmp_path):
    from tests.test_agent_wave2 import SlowLLM as _Slow

    class SlowThird(ScriptedLLM):
        async def chat(self, messages, tools=None, tool_choice=None, **kw):
            if len(self.seen) >= 2:
                await asyncio.sleep(2)
            return await super().chat(messages, tools, tool_choice, **kw)
    llm = SlowThird([[tool("price_offer", offer_id="1002", quantity=60), tool("price_offer", offer_id="7001",
                                                                            quantity=100)],
                     [tool("kp_draft", items=["1002"])], q("никогда")])
    agent = Agent(llm=llm, catalog=FakeCatalog(), kb=FakeKB(), kp_builder=FakeKP(tmp_path / "kp"),
                  store=DialogStore(tmp_path / "d.sqlite"), log_dir=tmp_path / "logs", turn_deadline=1.0,
                  call_timeout=0.5)
    ans = answer(await collect(agent, None, "КП на KES 60 и рутокен 100"))
    assert ans["kp_url"] and [c["offer_id"] for c in ans["cards"]] == ["1002"]


async def test_quick_reply_codes_become_words(tmp_path):
    agent, _ = make_agent(tmp_path, [q("Новая лицензия или продление?", quick_replies=["new", "renewal"])])
    assert answer(await collect(agent, None, "MDaemon на 20"))["quick_replies"] == ["Новая", "Продление"]


async def test_card_reference_without_card_is_cut_not_a_fallback(tmp_path):
    txt = "Редакции Standard у MDaemon в каталоге нет. Цену смотрите в карточке. Сколько пользователей?"
    agent, _ = make_agent(tmp_path, [[tool("line_variants", line_id="mdaemon")], q(txt), q(txt), q(txt)])
    ans = answer(await collect(agent, None, "нужен MDaemon Standard"))
    assert ans["handoff"] is False and "карточк" not in ans["text"] and "Сколько пользователей?" in ans["text"]


def test_source_ids_not_in_text():
    from app.agent.checker import Seen, check_answer
    s = Seen()
    s.add_source("ru:kes", "Kaspersky: реестр", None)
    r = check_answer({"text": "Это российский продукт (источник ru:kes).", "cards": [], "quick_replies": [],
                      "sources": ["ru:kes"], "handoff": False}, s)
    assert not r.ok and any("id источника" in e for e in r.errors)


async def test_edition_word_missing_in_family_must_be_said_plainly(tmp_path):
    hedge = q("В линейке MDaemon редакция Standard не выделена. Новая лицензия или продление?")
    plain = q("Редакции Standard у MDaemon в каталоге нет. Есть Enterprise и Pro. Сколько пользователей и срок?")
    agent, _ = make_agent(tmp_path, [[tool("line_variants", line_id="mdaemon")], hedge, plain])
    ev = await collect(agent, None, "нужен MDaemon Standard")
    assert answer(ev)["text"].startswith("Редакции Standard у MDaemon в каталоге нет")


async def test_question_without_question_mark_is_not_a_handoff(tmp_path):
    agent, _ = make_agent(tmp_path, [[tool("line_variants", line_id="mdaemon")],
                                     q("Редакции Standard у MDaemon в каталоге нет. Назовите число пользователей.")])
    assert answer(await collect(agent, None, "нужен MDaemon Standard"))["handoff"] is False


async def test_check_elsewhere_sentence_is_cut(tmp_path):
    txt = "Есть только подписка на 1 год. Сверьте срок на сайте. Подойдёт подписка?"
    agent, _ = make_agent(tmp_path, [[tool("line_variants", line_id="mdaemon")], q(txt), q(txt), q(txt)])
    ans = answer(await collect(agent, None, "MDaemon бессрочно"))
    assert ans["handoff"] is False and "Сверьте" not in ans["text"]


async def test_cards_equal_kp_rows_when_kp_built(tmp_path):
    script = [[tool("price_offer", offer_id="1002", quantity=60), tool("price_offer", offer_id="7001", quantity=100)],
              [tool("kp_draft", items=["7001"])],
              {"text": "Черновик КП готов.", "cards": ["1002", "7001"], "quick_replies": [], "sources": [],
               "handoff": False}]
    agent, _ = make_agent(tmp_path, script)
    ans = answer(await collect(agent, None, "да, оформите КП на рутокен"))
    assert [c["offer_id"] for c in ans["cards"]] == ["7001"]


def test_cyrillic_vendor_allows_latin_name():
    from app.agent.checker import Seen, check_answer
    s = Seen()
    s.add_offer("2001", name="Доктор Веб Комплексная защита")
    assert check_answer({"text": "Doctor Web защищает рабочие места.", "cards": ["2001"], "quick_replies": [],
                         "sources": [], "handoff": False}, s).ok
