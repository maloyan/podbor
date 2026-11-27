"""Replay of the 495 real requests (eval/replay.py): outcome codes, the unit check of a pack offer, the leak check of
the summary in git, GET /api/manager/replay, the manager tab and the doc blocks. Fixture strings are synthetic: no
text of the chat files is in this file."""
import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.agent.loop import Agent
from app.agent.memory import DialogStore
from app.api.main import create_app
from eval import replay as rp
from tests.fakes import FakeCatalog, FakeKB, FakeKP, ScriptedLLM

ROOT = Path(__file__).resolve().parents[1]
TOKEN = "t0k-replay-manager"
H = {"X-Manager-Token": TOKEN}


def _r(answer=None, done=None, error=None):
    return {"answer": answer, "done": done or {"usage": {"calls": 1}}, "error": error}


@pytest.mark.parametrize("r, want", [
    (_r(error="HTTP 500"), ("error", None)),
    (_r({"handoff": True, "handoff_code": "no_price", "cards": []}), ("handoff", "no_price")),
    (_r({"text": "ok", "cards": []}, {"degraded": True, "usage": {"calls": 0}}), ("degraded", None)),
    (_r({"cards": [{"offer_id": "1", "price": "1850"}]}), ("offer", None)),
    (_r({"cards": [{"offer_id": "1", "price": None, "price_text": "по запросу"}]}), ("unpriced_card", None)),
    (_r({"text": "Ответ", "cards": [], "sources": [{"id": "kb:how_to_order"}]}), ("kb", None)),
    (_r({"text": "Сколько рабочих мест нужно?", "cards": [], "sources": []}), ("question", None)),
    (_r({"text": "С этим не помогу, я консультант магазина.", "cards": []}), ("refusal", None)),
    (_r({"text": "Готово.", "cards": []}), ("other", None)),
])
def test_classify_by_code(r, want):
    assert rp.classify(r) == want


def test_path_class():
    assert rp.path_class({"usage": {"calls": 0}}) == "no_model"
    assert rp.path_class({"usage": {"calls": 1}}) == "one_call"
    assert rp.path_class({"usage": {"calls": 3}}) == "multi"


def test_pack_offer_total_in_its_own_unit():
    name = "Сканер, лицензия Enterprise на 1 год, на 1024 актива"
    bad = rp.pack_fact({"quantity": 1024, "total": "1966080000"}, name)
    assert bad and bad["field"] == "total_unit" and bad["ok"] is False
    assert rp.pack_fact({"quantity": 1, "total": "1920000"}, name) is None
    assert rp.pack_fact({"quantity": 2, "total": "3840000"}, name)["ok"] is True
    assert rp.pack_fact({"quantity": 30, "total": "55500"}, "Лицензия на 1 рабочее место") is None


def test_quantity_detection():
    assert rp._has_qty("нужно 30 лицензий")
    assert rp._has_qty("на 1024 актива")
    assert not rp._has_qty("сколько стоит антивирус")


def test_leak_check_long_strings_and_chat_runs():
    corpus = rp._norm("тестовая строка клиента про лицензию для нашего офиса на год вперёд")
    allowed = {"Очень длинное название линейки каталога, которое длиннее восьмидесяти символов, это нормально"}
    ok = {"demand": {"no_price": [{"name": next(iter(allowed)), "count": 3}]}, "n": 40}
    assert rp.leak_problems(ok, corpus, allowed) == []
    long_free = {"x": "a" * 81}
    assert any("not a catalog name" in p for p in rp.leak_problems(long_free, corpus, allowed))
    chat = {"x": "про лицензию для нашего офиса"}
    assert any("chat files" in p for p in rp.leak_problems(chat, corpus, allowed))
    # a catalog name that a client also typed is catalog text, not client text
    assert rp.leak_problems(chat, corpus, allowed | {"про лицензию для нашего офиса"}) == []


def _summary_names(s: dict) -> set[str]:
    keys = {"name", "vendor", "title", "class_title", "product"}
    out = set()

    def walk(o):
        if isinstance(o, dict):
            for k, v in o.items():
                if k in keys and isinstance(v, str):
                    out.add(v)
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    walk(s)
    return out


def test_summary_in_git_holds_no_chat_text():
    """eval/replay_summary.json: every string longer than 80 characters is a catalog name, and no Cyrillic text
    repeats a 25-character run of the chat files (when data/chats is on this machine)."""
    p = rp.SUMMARY_PATH
    if not p.exists():
        pytest.skip("no eval/replay_summary.json")
    s = json.loads(p.read_text(encoding="utf-8"))
    db = ROOT / "var" / "catalog.sqlite"
    if db.exists():
        allowed = rp.catalog_names(db)
    else:  # fresh clone: the long strings must at least sit in the name fields of the catalog tables
        allowed = rp.catalog_names(db) | _summary_names(s)
    chats = ROOT / "data" / "chats"
    corpus = rp.chat_corpus(rp.load_records(chats)) if chats.is_dir() and any(chats.glob("*.txt")) else None
    assert rp.leak_problems(s, corpus, allowed) == []
    assert isinstance(s.get("sample"), bool) and s["n"] <= s["total_records"]
    if s["sample"]:
        assert s["n"] < s["total_records"]


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("MANAGER_TOKEN", TOKEN)
    agent = Agent(llm=ScriptedLLM([]), catalog=FakeCatalog(), kb=FakeKB(), kp_builder=FakeKP(tmp_path / "kp"),
                  store=DialogStore(tmp_path / "d.sqlite"), log_dir=tmp_path / "logs")
    web = tmp_path / "web"
    web.mkdir()
    (web / "index.html").write_text("<html>shop</html>")
    return TestClient(create_app(agent=agent, web_dir=web))


def test_replay_endpoint(client, tmp_path, monkeypatch):
    f = tmp_path / "replay_summary.json"
    monkeypatch.setenv("REPLAY_SUMMARY_PATH", str(f))
    assert client.get("/api/manager/replay").status_code == 401
    r = client.get("/api/manager/replay", headers=H)
    assert r.status_code == 404 and "eval.replay" in r.json()["detail"]
    f.write_text(json.dumps({"sample": True, "n": 2, "total_records": 495}), encoding="utf-8")
    r = client.get("/api/manager/replay", headers=H)
    assert r.status_code == 200 and r.json()["n"] == 2


def _rows():
    base = {"kind": "turn1", "page_url": "", "sent": "вопрос", "dialog_id": None, "kp": False, "steps": [],
            "t_first_ms": 50, "t_first_step_ms": 300, "t_total_ms": 2000, "calls": 1, "tokens_in": 100, "tokens_out": 10,
            "tokens_cached": 0, "cost_rub": 0.1, "path": "one_call", "path_class": "one_call", "error": None}
    return [{"kind": "meta", "model": "m", "commit": "abc1234", "date": "2026-11-27T10:00:00+03:00"},
            {**base, "record": "1", "category": "Цена", "outcome": "offer", "handoff_code": None, "t_answer_ms": 2000,
             "cards": [], "sources": []},
            {**base, "record": "2", "category": "Цена", "outcome": "handoff", "handoff_code": "no_price",
             "t_answer_ms": 4000, "cards": [], "sources": []},
            {**base, "record": "3", "category": "Прочее", "outcome": "kb", "handoff_code": None, "t_answer_ms": 1000,
             "cards": [], "sources": [{"id": "kb:how_to_order", "title": "t"}], "calls": 0, "path_class": "no_model"},
            {**base, "record": "2", "kind": "turn2", "category": "Цена", "outcome": "offer", "handoff_code": None,
             "t_answer_ms": 3000, "cards": [], "sources": []}]


def test_summarize_numbers_without_catalog():
    recs = [rp.Record(i, "x", "", "вопрос") for i in ("1", "2", "3")]
    s = rp.summarize(_rows(), None, None, recs)
    assert s["n"] == 3 and s["sample"] is True
    assert s["outcomes"]["offer"] == 1 and s["handoff_reasons"] == {"no_price": 1}
    assert s["closed_first_turn"] == 2 and s["answered_without_manager"] == 2
    assert s["followup"]["closed"] == 1 and s["followup"]["closed_in_two_turns"] == 3
    assert s["manager_time"]["manager_minutes_saved"] == 3 * 30
    assert s["manager_time"]["wait_minutes_removed"] == 2 * 2
    assert s["demand"]["kb_topics"][0]["id"] == "kb:how_to_order"
    assert s["run"]["commit"] == "abc1234" and s["paths"]["no_model"] == 1


def test_manager_tab_and_doc_blocks():
    h = (ROOT / "web" / "manager.html").read_text(encoding="utf-8")
    j = (ROOT / "web" / "manager.js").read_text(encoding="utf-8")
    assert 'data-tab="replay"' in h and "Спрос: 495 обращений" in h and "Спрос и разбор 495 обращений" in j
    assert "/api/manager/replay" in j and "выборка " in j and "текст обращений на стенде не хранится" in j
    for t in ("Спрашивают, а цены нет", "Спрашивают, а в каталоге нет", "Частые вопросы без ответа в базе знаний"):
        assert t in j
    css = h[h.index("tab «Спрос и разбор"):h.index("phone: the list and the dialog")]
    assert "#" not in css.replace("#detail", ""), "replay styles use only the brand tokens"
    sys.path.insert(0, str(ROOT / "tools"))
    import replay_doc  # noqa: PLC0415
    doc = (ROOT / "docs" / "REPLAY.md").read_text(encoding="utf-8")
    assert "<!-- REPLAY_NUMBERS -->" in doc and "<!-- REPLAY_DEMAND -->" in doc
    if rp.SUMMARY_PATH.exists():
        s = json.loads(rp.SUMMARY_PATH.read_text(encoding="utf-8"))
        assert replay_doc.render(doc, s) == doc, "docs/REPLAY.md is out of date: make replay-doc"


# ---------------------------------------------------------------- 2026-11-27: honest classes, demand, reruns
PARTIAL = "Точный ответ на этот вопрос даст оператор: нажмите «Позвать оператора», он ответит здесь. Или уточните."


@pytest.mark.parametrize("r, want", [
    (_r({"text": "Счёт придёт на почту. Вы оформляете на организацию?", "cards": [],
         "sources": [{"id": "kb:get_invoice"}]}), ("question", None)),
    (_r({"text": "Есть ли НДС? Да, цены с НДС.", "cards": [], "sources": [{"id": "kb:price_vat"}]}), ("kb", None)),
    (_r({"text": PARTIAL, "cards": [], "quick_replies": ["Позвать оператора"], "confidence": "low"}),
     ("timeout_fallback", None)),
    (_r({"text": "Какой продукт нужен?", "cards": [], "confidence": "low"}, {"path": "multi", "usage": {"calls": 4}})
     | {"t_answer_ms": 16010}, ("timeout_fallback", None)),
    (_r({"text": "Какой срок нужен?", "cards": [], "confidence": "low"}, {"path": "deadline_code",
                                                                       "usage": {"calls": 3}}) | {"t_answer_ms": 16010},
     ("question", None)),
    (_r({"text": "Сколько мест?", "cards": [], "confidence": "medium"}) | {"t_answer_ms": 16010}, ("question", None)),
])
def test_classify_honest_classes(r, want):
    assert rp.classify(r) == want


def test_row_outcome_reclassifies_old_rows():
    base = {"cards": [], "path": "multi", "confidence": "medium", "t_answer_ms": 3000}
    assert rp.row_outcome({**base, "outcome": "kb", "answer_text": "Ответ. Нужна помощь?"}) == "question"
    assert rp.row_outcome({**base, "outcome": "kb", "answer_text": "Ответ."}) == "kb"
    assert rp.row_outcome({**base, "outcome": "kb", "answer_text": "x" * 599 + "?", "ends_question": False}) == "kb"
    assert rp.row_outcome({**base, "outcome": "kb", "answer_text": "x" * 600 + "?"}) == "kb"  # cut: end unknown
    assert rp.row_outcome({**base, "outcome": "question", "answer_text": PARTIAL}) == "timeout_fallback"
    assert rp.row_outcome({**base, "outcome": "question", "answer_text": "Сколько?", "confidence": "low",
                           "t_answer_ms": 16011}) == "timeout_fallback"
    assert rp.row_outcome({**base, "outcome": "handoff", "answer_text": PARTIAL}) == "handoff"
    assert rp.row_outcome({**base, "outcome": "offer", "answer_text": PARTIAL}) == "offer"


def test_step_args_keep_ids_only():
    s = {"tool": "pick_offer", "args": {"line_id": "kaspersky/kes-std", "quantity": 20, "slots": {"x": 1}}}
    assert rp.step_args(s) == {"line_id": "kaspersky/kes-std"}
    assert rp.step_args({"tool": "catalog_search", "args": {"query": "ms power bi", "_by": "code"}}) == \
        {"query": "ms power bi"}
    assert rp.step_args({"tool": "catalog_search", "args": {"query": "что-то от модели"}}) == {}
    assert rp.step_args({"tool": "handoff", "args": {"code": "no_price", "reason": "длинный текст"}}) == \
        {"code": "no_price"}
    row = {"steps": [{"tool": "catalog_search", "args": {"query": "power bi"}},
                     {"tool": "line_variants", "args": {"line_id": "microsoft/power-bi: Power BI"}},
                     {"tool": "price_offer", "args": {"offer_id": "42"}}], "cards": [{"offer_id": "7"}]}
    assert rp.agent_ids(row) == {"lines": ["microsoft/power-bi"], "offers": ["42", "7"], "query": "power bi"}


def _mini_catalog(path):
    import sqlite3
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE lines (line_id TEXT, title TEXT, vendor TEXT, vendor_slug TEXT, n_offers INT, "
                "n_priced INT)")
    con.execute("CREATE TABLE offers (id TEXT, line_id TEXT, vendor TEXT, vendor_slug TEXT, price_num REAL, url TEXT)")
    con.execute("INSERT INTO lines VALUES ('microsoft/sql-2017', 'SQL Server 2017', 'Microsoft', 'microsoft', 1, 1)")
    con.execute("INSERT INTO lines VALUES ('microsoft/office-hb-2024', 'Office 2024', 'Microsoft', 'microsoft', 1, 1)")
    con.execute("INSERT INTO offers VALUES ('2024', 'microsoft/sql-2017', 'Microsoft', 'microsoft', 100, "
                "'https://store.softline.ru/microsoft/sql-server-2017-2024/')")
    con.execute("INSERT INTO offers VALUES ('473582', 'microsoft/office-hb-2024', 'Microsoft', 'microsoft', 36584, "
                "'https://store.softline.ru/microsoft/ep2-1-473582/')")
    con.commit()
    con.close()


def test_page_url_year_is_not_an_offer_id(tmp_path):
    db = tmp_path / "c.sqlite"
    _mini_catalog(db)
    cv = rp.CatalogView(db)
    assert cv.offer_by_url("https://store.softline.ru/microsoft/microsoft-office-dlya-doma-i-biznesa-2024/") is None
    assert cv.offer_by_url("https://store.softline.ru/microsoft/ep2-1-473582/")["offer_id"] == "473582"
    assert cv.offer_by_url("https://store.softline.ru/microsoft/sql-server-2017-2024/")["offer_id"] == "2024"


def test_ids_filter_and_compare(tmp_path):
    f = tmp_path / "ids.txt"
    f.write_text("101838\n102883, 100628", encoding="utf-8")
    assert rp.parse_ids("1,2 3", None) == {"1", "2", "3"}
    assert rp.parse_ids(None, str(f)) == {"101838", "102883", "100628"}
    assert rp.parse_ids(None, None) == set()
    old, new = tmp_path / "old.jsonl", tmp_path / "new.jsonl"
    row = {"kind": "turn1", "cards": [], "path": "multi", "confidence": "medium", "t_answer_ms": 2000,
           "answer_text": "Ответ."}
    old.write_text("\n".join(json.dumps({**row, "record": k, "outcome": o}) for k, o in
                             [("1", "question"), ("2", "handoff"), ("3", "kb"), ("4", "offer")]), encoding="utf-8")
    new.write_text("\n".join(json.dumps({**row, "record": k, "outcome": o}) for k, o in
                             [("1", "offer"), ("2", "handoff"), ("3", "offer"), ("4", "offer"), ("5", "kb")]),
                   encoding="utf-8")
    c = rp.compare_runs(old, new)
    assert c["common"] == 4 and c["changed"] == 2
    assert c["moves"] == {"question -> offer": 1, "kb -> offer": 1}
    assert rp.compare_runs(old, new, {"1"})["changed"] == 1


def test_summary_classes_and_no_oracle_without_catalog():
    rows = _rows() + [{**_rows()[1], "record": "4", "outcome": "question", "answer_text": PARTIAL}]
    recs = [rp.Record(i, "x", "", "вопрос") for i in ("1", "2", "3", "4")]
    s = rp.summarize(rows, None, None, recs)
    assert s["outcomes"]["timeout_fallback"] == 1
    assert s["answered_without_manager"] == 2  # 4 records - 1 hand-off - 1 turn-cap fallback
    assert s["true_success"] is None and s["classes"]["turn_cap_fallback"] == "timeout_fallback"


# wave 13, item 8: the knowledge-base class of the code oracle needs a how-to / order / key / invoice / documents
# intent AND no product to price. Synthetic messages.
@pytest.mark.parametrize("msg, want", [
    ("Ключ не пришёл после оплаты, что делать?", True),
    ("Как получить закрывающие документы?", True),
    ("Нужен антивирус, нужно установить на 50 ПК, сколько стоит", False),     # install word + price ask
    ("Нужен договор поставки и цена на KL4863RAKFS", False),                  # article in the message
    ("Цена с НДС на лицензию Касперский на 20 ПК?", False),                   # VAT word only
    ("Подготовьте реквизиты для КП на 10 лицензий", False),                   # requisites word only
])
def test_oracle_kb_intent(msg, want):
    assert rp.kb_intent(msg) is want
