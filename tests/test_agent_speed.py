"""Wave 5: speed. Prefetch by code before the first model call, fast paths with no model, repair in code instead of
a second model call, safe streaming of the answer text, the reasoning router, parallel dialogs. Scripted fake model,
no network."""
import asyncio
import json
import time
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.agent import prefetch as pf
from app.agent.checker import Seen, check_answer
from app.agent.loop import Agent
from app.agent.memory import DialogStore
from app.agent.notify import TelegramNotifier
from app.agent.repair import repair
from app.agent.stream import TextStreamer
from app.api.main import create_app
from tests.fakes import FakeCatalog, FakeKB, FakeKP, StreamingScriptedLLM, tool


@pytest.fixture
def speed_on(monkeypatch):
    monkeypatch.setenv("PREFETCH", "1")
    monkeypatch.setenv("FAST_PATHS", "1")
    monkeypatch.setenv("STREAM_TEXT", "1")


class ScoredKB(FakeKB):
    """FakeKB with the score field of the real knowledge base (app/kb: coverage score 0..1)."""

    def __init__(self, score=0.9):
        self.score = score

    def search(self, query, k=3):
        return [{**e, "kind": "entry", "score": self.score} for e in super().search(query, k)]


def make_agent(tmp_path, script, kb=None, **kw):
    llm = StreamingScriptedLLM(script, **kw)
    agent = Agent(llm=llm, catalog=FakeCatalog(), kb=kb or FakeKB(), kp_builder=FakeKP(tmp_path / "kp"),
                  store=DialogStore(tmp_path / "d.sqlite"), log_dir=tmp_path / "logs",
                  notifier=TelegramNotifier(None, None))
    return agent, llm


async def collect(agent, did, msg, page_url=None):
    return [e async for e in agent.run_turn(did, msg, page_url)]


def of(ev, kind):
    return [e.data for e in ev if e.type == kind]


def ans(text, **kw):
    return {"text": text, "cards": [], "quick_replies": [], "sources": [], "handoff": False, **kw}


# ---------------------------------------------------------------- 1. the prefetch plan (pure)

@pytest.mark.parametrize("text,qty", [("Касперский на 50 сотрудников", 50), ("KL4863RAPF5 40 шт цена?", 40),
                                      ("рутокен лайт 100шт", 100), ("30 nodes, 1 year", 30), ("50", 50),
                                      ("Нужно на 19.", 19), ("лицензия на 1 год", None),
                                      ("5 компьютеров на 1 и 2 года", 5)])
def test_client_quantity(text, qty):
    assert pf.client_quantity(text) == qty


@pytest.mark.parametrize("text,slots", [
    ("новая лицензия на 1 год", {"term_months": 12, "license_kind": "new"}),
    ("продление на 2 года", {"term_months": 24, "license_kind": "renewal"}),
    ("бессрочную лицензию", {"term_months": 0}),
    ("на 1 и 2 года", {}),                                   # two terms: nothing is assumed
    ("для школы на год", {"term_months": 12, "org_type": "academic"}),
])
def test_client_slots(text, slots):
    assert pf.client_slots(text) == slots


def test_product_query_strips_greeting_intent_and_quantity():
    q = pf.product_query("Здравствуйте! Подскажите, сколько стоит Kaspersky Endpoint Security для бизнеса "
                         "Стандартный на 50 узлов?", {"kaspersky": "kaspersky"})
    assert q == "Kaspersky Endpoint Security для бизнеса Стандартный"
    assert pf.product_query("не знаю, что нужно, хотим защитить почту", {}) is None


def test_plan_articles_go_to_lookup_with_quantity():
    p = pf.plan_first("KL4313RAQFS на 60 ящиков, сколько стоит?", codes=["KL4313RAQFS"], page_info=None, slots={},
                      turn_no=1)
    assert p.calls == [("lookup_list", {"items": [{"code": "KL4313RAQFS", "quantity": 60}]})]


def test_plan_kb_topic_and_operator_and_tender():
    assert pf.plan_first("как оплатить картой?", codes=[], page_info=None, slots={}, turn_no=1).calls[0][0] == \
        "kb_search"
    assert pf.plan_first("позовите оператора", codes=[], page_info=None, slots={}, turn_no=1).calls == []
    assert pf.plan_first("тендер на Kaspersky", codes=[], page_info=None, slots={}, turn_no=1).calls == []


def test_plan_page_product_with_price_ask_and_quantity():
    p = pf.plan_first("сколько стоит на 60 пользователей?", codes=[], page_info="offer_id=3001: Kaspersky Security",
                      slots={}, turn_no=1)
    assert p.calls == [("price_offer", {"offer_id": "3001", "quantity": 60})]


def test_plan_short_answer_about_known_line_on_a_later_turn():
    p = pf.plan_first("на 60", codes=[], page_info=None, slots={"line_id": "kes-std", "term_months": 12}, turn_no=2)
    assert p.calls == [("pick_offer", {"line_id": "kes-std", "quantity": 60, "slots": {"term_months": 12}})]


def test_plan_second_needs_the_named_line_and_a_default_pick():
    plan = pf.Plan(product_query="Kaspersky Endpoint Security для бизнеса Стандартный", quantity=60)
    data = {"lines": [{"line_id": "kes-std", "title": "Kaspersky Endpoint Security для бизнеса Стандартный",
                       "default_pick": {"offer_id": "1002"}}]}
    assert pf.plan_second(data, plan) == [("price_offer", {"offer_id": "1002", "quantity": 60})]
    data["lines"][0]["title"] = "Dr.Web Desktop Security Suite"
    assert pf.plan_second(data, plan) == []


# ---------------------------------------------------------------- 2. the incremental checker of the stream

def feed_all(streamer, text, step):
    out = []
    for i in range(0, len(text), step):
        out += streamer.feed(text[i:i + step])
    return out


@pytest.mark.parametrize("step", [1, 2, 3, 5, 11])
def test_stream_holds_a_price_split_across_chunks(step):
    raw = json.dumps({"text": "Подобрал позицию. Цена 12 500 ₽ за пакет. Подходит?", "cards": []}, ensure_ascii=False)
    s = TextStreamer(lambda x: "₽" not in x and not any(c.isdigit() for c in x))
    out = feed_all(s, raw, step)
    assert out == ["Подобрал позицию. "] and s.blocked
    assert "12" not in s.streamed


@pytest.mark.parametrize("step", [1, 4, 9])
def test_stream_decimal_and_versions_do_not_split(step):
    raw = json.dumps({"text": "КриптоПро CSP 5.0 есть в каталоге. Подходит?"}, ensure_ascii=False)
    s = TextStreamer(lambda x: True)
    assert feed_all(s, raw, step) == ["КриптоПро CSP 5.0 есть в каталоге. ", "Подходит?"]


@pytest.mark.parametrize("step", [1, 2, 6])
def test_stream_json_escapes_inside_text(step):
    raw = '{"text": "Версия \\"Стандарт\\" есть.\\nВторая строка \\u0436\\u0434\\u0451\\u0442.", "cards": []}'
    s = TextStreamer(lambda x: True)
    out = feed_all(s, raw, step)
    assert "".join(out) == 'Версия "Стандарт" есть.\nВторая строка ждёт.'


def test_stream_a_product_name_split_across_sentences_is_checked_per_sentence():
    seen_names = {"kaspersky"}

    def check(sent):
        return all(w.lower() in seen_names for w in __import__("re").findall(r"[A-Za-z]+", sent))
    raw = json.dumps({"text": "Есть Kaspersky. Есть и Cursor. Ещё фраза."})
    s = TextStreamer(check)
    assert feed_all(s, raw, 3) == ["Есть Kaspersky. "]
    assert s.blocked and "Cursor" not in s.streamed


@pytest.mark.parametrize("raw", ["Сейчас поищу в каталоге", '{"cards": [], "text": "x. y."}', "[1, 2]"])
def test_stream_never_sends_content_that_is_not_a_text_first_json(raw):
    s = TextStreamer(lambda x: True)
    assert feed_all(s, raw, 4) == [] and s.mode == "off"


def test_stream_accepts_a_json_fence():
    s = TextStreamer(lambda x: True)
    assert feed_all(s, '```json\n{\n  "text": "Да. Есть."}\n```', 3) == ["Да. ", "Есть."]


def test_agent_sentence_check_blocks_unseen_names_money_and_placeholders(tmp_path):
    agent, _ = make_agent(tmp_path, [])
    seen = Seen()
    seen.add_offer("1002", "Kaspersky Endpoint Security для бизнеса Стандартный")
    from app.agent.tools import ToolContext
    ctx = ToolContext(catalog=agent.catalog, kb=agent.kb, kp_builder=None, store=agent.store, dialog_id="d",
                      seen=seen, picks={})
    ok = agent._sentence_check(ctx, "нужен касперский", "ru")
    assert ok("Kaspersky Endpoint Security подходит для 50 узлов.")
    assert not ok("Cursor подходит.")
    assert not ok("Цена 2 650 ₽ за узел.")
    assert not ok("Итого {{total:1002}}.")
    assert not ok("Менеджер свяжется с вами.")
    assert not ok("Артикул KL4863RAQFS.")


# ---------------------------------------------------------------- 3. repair in code

def test_repair_drops_unknown_ids_and_buttons():
    a = {"text": "Вот вариант.", "cards": ["1002", "zzz"], "quick_replies": ["Cursor Pro", "Да"],
         "sources": ["kb:x", "offer:1002"], "handoff": False}
    out = repair(a, ["cards: id «zzz» не приходил из инструментов",
                     "sources: id «kb:x» не приходил из инструментов",
                     "quick_replies: название «Cursor» не найдено в результатах инструментов"])
    assert out["cards"] == ["1002"] and out["sources"] == ["offer:1002"] and out["quick_replies"] == ["Да"]


def test_repair_money_of_the_one_card_becomes_a_placeholder():
    a = {"text": "Итого 159 000 ₽ за 60 узлов.", "cards": ["1002"], "quick_replies": [], "sources": [],
         "handoff": False}
    out = repair(a, ["text: похоже на сумму денег «159 000 ₽» (цену пиши плейсхолдером)"],
                 picks={"1002": {"total": "159000", "quantity": 60}}, prices={"1002": Decimal("2650")})
    assert out["text"] == "Итого {{total:1002}} за 60 узлов."


def test_repair_money_with_two_cards_has_no_safe_fix():
    a = {"text": "Итого 159 000 ₽.", "cards": ["1002", "2001"], "quick_replies": [], "sources": [], "handoff": False}
    assert repair(a, ["text: похоже на сумму денег «159 000 ₽»"], picks={"1002": {"total": "159000"}}) is None


def test_repair_deletes_a_plain_sentence_with_an_unseen_name_but_never_a_question_or_a_no():
    a = {"text": "Подобрал позицию для 60 узлов. Аналог Cursor тоже хорош. Подготовить КП?", "cards": ["1002"],
         "quick_replies": [], "sources": [], "handoff": False}
    out = repair(a, ["text: название «Cursor» не найдено в результатах инструментов"])
    assert out["text"] == "Подобрал позицию для 60 узлов. Подготовить КП?"
    b = {**a, "text": "Подобрал позицию. Нужен ли Cursor?"}
    assert repair(b, ["text: название «Cursor» не найдено в результатах инструментов"]) is None
    c = {**a, "text": "Подобрал позицию. Cursor в каталоге нет."}
    assert repair(c, ["text: название «Cursor» не найдено в результатах инструментов"]) is None


def test_repair_unknown_error_kind_has_no_fix():
    assert repair(ans("x"), ["поле text: нужна непустая строка"]) is None


async def test_loop_repairs_in_code_with_no_second_model_call(tmp_path):
    script = [[tool("pick_offer", line_id="kes-std", quantity=60, slots={"license_kind": "new"})],
              ans("Подобрал Kaspersky Endpoint Security на 60 узлов. Есть ещё Cursor для команды.", cards=["1002"],
                  sources=["kb:nope"])]
    agent, llm = make_agent(tmp_path, script)
    ev = await collect(agent, None, "Kaspersky Endpoint Security для бизнеса Стандартный на 60 узлов")
    a = of(ev, "answer")[0]
    done = of(ev, "done")[0]
    assert "Cursor" not in a["text"] and [c["offer_id"] for c in a["cards"]] == ["1002"]
    assert done["usage"]["calls"] == 2 and done["repaired"] == 1 and done["retries"] == 0
    assert not [s for s in of(ev, "step") if s["tool"] == "checker"]


# ---------------------------------------------------------------- 4. prefetch in the loop

async def test_prefetch_runs_code_steps_and_the_model_answers_in_one_call(tmp_path, speed_on):
    def final(messages):
        # the first model request already holds the code's tool calls and results, and the note
        tool_msgs = [m for m in messages if m["role"] == "tool"]
        assert [m["name"] for m in tool_msgs] == ["catalog_search", "pick_offer"]
        assert "НАЙДЕНО КОДОМ ДО ОТВЕТА" in messages[1]["content"]
        return ans("Подобрал Kaspersky Endpoint Security для бизнеса Стандартный на 60 узлов: новая лицензия "
                   "на 12 месяцев.", cards=["1002"])
    agent, llm = make_agent(tmp_path, [final])
    ev = await collect(agent, None, "Сколько стоит Kaspersky Endpoint Security для бизнеса Стандартный, новая лицензия, "
                                    "на 60 узлов?")
    steps = of(ev, "step")
    code = [s for s in steps if s.get("by") == "code"]
    assert [s["tool"] for s in code] == ["catalog_search", "pick_offer"]
    assert all(s["ms"] >= 0 and s["label"] for s in code)
    done = of(ev, "done")[0]
    assert done["usage"]["calls"] == 1 and done["path"] == "one_call"
    assert done["prefetch"] == ["catalog_search", "pick_offer"]
    a = of(ev, "answer")[0]
    assert [c["offer_id"] for c in a["cards"]] == ["1002"] and a["cards"][0]["total"] == "159000"
    # the exact priced position went out early as cards, before the answer
    kinds = [e.type for e in ev]
    assert "cards" in kinds and kinds.index("cards") < kinds.index("answer")
    # the router: the first call has the short reasoning because code found an exact answer
    assert llm.kwargs[0].get("reasoning") == "low"
    # the trace of the dialog shows the code steps with their real names
    trace = agent.store.steps(done["dialog_id"])
    assert [t["tool"] for t in trace if t["args"].get("_by") == "code"] == ["catalog_search", "pick_offer"]


async def test_prefetch_guess_that_finds_nothing_is_not_shown_to_the_model(tmp_path, speed_on):
    def final(messages):
        assert not [m for m in messages if m["role"] == "tool"]
        assert "НАЙДЕНО КОДОМ" not in messages[1]["content"]
        return ans("Уточните, пожалуйста, какой продукт нужен?")
    agent, llm = make_agent(tmp_path, [final])
    ev = await collect(agent, None, "Нужен Zzyzx Qwerty")
    # wave 6 (M1): a product that the catalog does not know at all is answered by code, with no model call
    assert of(ev, "done")[0]["usage"]["calls"] == 0 and of(ev, "done")[0]["path"] == "fast_not_in_catalog"
    ev = await collect(agent, None, "Нужен Zzyzx Qwerty, как его оплатить картой?")
    assert of(ev, "done")[0]["usage"]["calls"] == 1
    # wave 11, item 12: every call uses the short default reasoning (REASONING_DEFAULT=low), not the model default;
    # the old «None» expectation is stale
    assert llm.kwargs[0].get("reasoning") == "low"


async def test_prefetch_off_by_flag(tmp_path, monkeypatch):
    monkeypatch.setenv("PREFETCH", "0")
    agent, llm = make_agent(tmp_path, [ans("Какой продукт нужен?")])
    ev = await collect(agent, None, "Сколько стоит Kaspersky Endpoint Security для бизнеса Стандартный на 60 узлов?")
    assert not [s for s in of(ev, "step") if s.get("by") == "code"]


# ---------------------------------------------------------------- 5. fast paths with no model call

async def test_fast_path_exact_article_with_quantity(tmp_path, speed_on):
    agent, llm = make_agent(tmp_path, [])  # an empty script: any model call fails the test
    ev = await collect(agent, None, "KL4313RAQFS на 60 ящиков, сколько стоит?")
    a = of(ev, "answer")[0]
    done = of(ev, "done")[0]
    assert done["usage"]["calls"] == 0 and done["path"] == "fast_exact" and llm.seen == []
    assert [c["offer_id"] for c in a["cards"]] == ["3001"] and a["cards"][0]["total"] == "75000"
    assert "карточке" in a["text"] and not a["handoff"]


@pytest.mark.parametrize("msg", ["KL4313RAQFS на 60 ящиков, подготовьте КП",   # a КП ask goes to the model
                                 "KL4313RAQFS сколько стоит?",                  # no quantity
                                 "KL4313RAQFS на 60 ящиков, дайте скидку"])     # terms
async def test_fast_path_exact_falls_back_to_the_model(tmp_path, speed_on, msg):
    agent, llm = make_agent(tmp_path, [ans("Сколько ящиков нужно?")])
    ev = await collect(agent, None, msg)
    assert of(ev, "done")[0]["usage"]["calls"] == 1


async def test_fast_path_kb_answer_with_source(tmp_path, speed_on):
    agent, llm = make_agent(tmp_path, [], kb=ScoredKB(0.9))
    ev = await collect(agent, None, "цены с ндс указаны?")
    a = of(ev, "answer")[0]
    done = of(ev, "done")[0]
    assert done["usage"]["calls"] == 0 and done["path"] == "fast_kb"
    assert "НДС" in a["text"] and a["sources"] and a["sources"][0]["id"] == "kb:vat"


async def test_fast_path_kb_low_score_goes_to_the_model(tmp_path, speed_on):
    agent, llm = make_agent(tmp_path, [ans("Цены указаны с НДС.", sources=["kb:vat"])], kb=ScoredKB(0.5))
    ev = await collect(agent, None, "цены с ндс указаны?")
    assert of(ev, "done")[0]["usage"]["calls"] == 1


async def test_fast_paths_off_by_flag(tmp_path, speed_on, monkeypatch):
    monkeypatch.setenv("FAST_PATHS", "0")
    agent, llm = make_agent(tmp_path, [ans("Подобрал позицию.", cards=["3001"])])
    ev = await collect(agent, None, "KL4313RAQFS на 60 ящиков, сколько стоит?")
    assert of(ev, "done")[0]["usage"]["calls"] == 1


async def test_path_shares_in_stats(tmp_path, speed_on):
    agent, llm = make_agent(tmp_path, [ans("Какой продукт нужен?")], kb=ScoredKB(0.9))
    await collect(agent, None, "KL4313RAQFS на 60 ящиков, сколько стоит?")
    await collect(agent, None, "цены с ндс указаны?")
    await collect(agent, None, "привет")
    await collect(agent, None, "позовите оператора")
    paths = agent.store.stats()["paths"]
    assert paths["fast_exact"] == 1 and paths["fast_kb"] == 1 and paths["one_call"] == 1
    assert paths["fast_operator"] == 1


# ---------------------------------------------------------------- 6. streaming in the loop

async def test_stream_sends_checked_sentences_before_the_answer(tmp_path, speed_on):
    script = [[tool("pick_offer", line_id="kes-std", quantity=60, slots={"license_kind": "new"})],
              ans("Подобрал Kaspersky Endpoint Security для бизнеса Стандартный. Итого {{total:1002}} за 60 узлов. "
                  "Подготовить КП?", cards=["1002"])]
    agent, llm = make_agent(tmp_path, script, chunk=4)
    ev = await collect(agent, None, "Kaspersky Endpoint Security на 60 узлов, новая лицензия")
    deltas = of(ev, "delta")
    a = of(ev, "answer")[0]
    assert [d["text"] for d in deltas] == ["Подобрал Kaspersky Endpoint Security для бизнеса Стандартный. "]
    kinds = [e.type for e in ev]
    assert kinds.index("delta") < kinds.index("answer")
    assert a["text"].startswith(deltas[0]["text"].strip()) and a.get("stream_replaced") is False
    assert "159 000" in a["text"]  # the placeholder sentence came only in the checked answer


async def test_stream_of_a_rejected_answer_is_replaced(tmp_path, speed_on):
    script = [ans("Есть отличный вариант. Возьмите Cursor Pro, он лучше."),
              ans("Уточните, какой продукт нужен?")]
    agent, llm = make_agent(tmp_path, script)
    ev = await collect(agent, None, "что посоветуете?")
    assert [d["text"] for d in of(ev, "delta")] == ["Есть отличный вариант. "]
    a = of(ev, "answer")[0]
    assert a["text"] == "Уточните, какой продукт нужен?" and a["stream_replaced"] is True


async def test_no_stream_in_assist_mode(tmp_path, speed_on):
    agent, llm = make_agent(tmp_path, [ans("Есть отличный вариант. Подходит?")])
    agent.mode = "assist"
    ev = await collect(agent, None, "что посоветуете?")
    assert of(ev, "delta") == []


async def test_no_stream_by_flag(tmp_path, speed_on, monkeypatch):
    monkeypatch.setenv("STREAM_TEXT", "0")
    agent, llm = make_agent(tmp_path, [ans("Есть отличный вариант. Подходит?")])
    ev = await collect(agent, None, "что посоветуете?")
    assert of(ev, "delta") == []


def test_api_passes_delta_events(tmp_path, speed_on):
    agent, llm = make_agent(tmp_path, [ans("Есть отличный вариант. Подходит?")])
    app = create_app(agent=agent, web_dir=tmp_path / "web")
    with TestClient(app) as c:
        r = c.post("/api/chat", json={"message": "что посоветуете?"})
    body = r.text
    assert "event: delta" in body and body.index("event: delta") < body.index("event: answer")


# ---------------------------------------------------------------- 7. parallel dialogs do not serialize

async def test_five_parallel_turns_do_not_serialize(tmp_path):
    n = 5
    script = [ans("Какой продукт нужен?") for _ in range(n)]
    agent, llm = make_agent(tmp_path, script, delay=0.3)
    t0 = time.monotonic()
    await asyncio.gather(*(collect(agent, None, "привет") for _ in range(n)))
    wall = time.monotonic() - t0
    assert wall < 0.3 * n * 0.5, wall  # serial would be 1.5 s


def test_check_answer_accepts_a_fast_answer_dict():
    seen = Seen()
    seen.add_offer("3001", "Kaspersky Security для почтовых серверов")
    r = check_answer({"text": "Нашёл позицию по вашему артикулу: цена и сумма на ваше количество — в карточке ниже.",
                      "cards": ["3001"], "quick_replies": [], "sources": [], "handoff": False}, seen)
    assert r.ok


# ---------------------------------------------------------------- 8. prefetch regressions found by the eval run

def test_plan_skips_a_list_of_positions():
    t = "Нужно КП на список: 1) Kaspersky Endpoint Security, 25 узлов; 2) КриптоПро CSP 5.0, 3 шт; 3) Office"
    assert pf.plan_first(t, codes=[], page_info=None, slots={}, turn_no=1).calls == []


def test_a_band_range_is_not_a_quantity():
    assert pf.client_quantity("стандартный russian edition. 100-149 node 1 year renewal") is None


def test_terms_are_not_part_of_the_product_query():
    q = pf.product_query("счет на Kaspersky Endpoint Security на 5 компьютеров на 1 и 2 года", {"kaspersky": "k"})
    assert "год" not in q and "2" not in q


def test_page_offer_counts_only_when_its_id_is_in_the_url():
    assert pf.page_ids("offer_id=402267: AnyDesk", "https://store.softline.ru/anydesk/-402267/") == ("402267", None)
    assert pf.page_ids("offer_id=2024: SQL Server", "https://store.softline.ru/microsoft/office-2024/")[0] is None
    assert pf.page_ids("offer_id=555: X", "https://store.softline.ru/a/b/")[0] is None


def test_no_product_page_prefetch_for_a_price_question():
    p = pf.plan_first("сколько стоит лицензия для юрлица на год?", codes=[], page_info="offer_id=402267: AnyDesk",
                      slots={}, turn_no=1, page_cached=True, page_url="https://store.softline.ru/anydesk/-402267/")
    assert not [c for c in p.calls if c[0] == "product_page"]


def test_lookup_items_carry_the_client_slots():
    p = pf.plan_first("KL4863RAQFS продление на 2 года на 60 узлов", codes=["KL4863RAQFS"], page_info=None, slots={},
                      turn_no=1)
    assert p.calls[0][1]["items"][0]["slots"] == {"term_months": 24, "license_kind": "renewal"}
