import json

import pytest
from fastapi.testclient import TestClient

from app.agent.loop import Agent
from app.agent.memory import DialogStore
from app.api.main import create_app
from tests.fakes import FakeCatalog, FakeKB, FakeKP, ScriptedLLM, tool

TOKEN = "t0k-manager"


def parse_sse(body: str) -> list[tuple[str, dict]]:
    out = []
    for block in body.strip().split("\n\n"):
        ev, data = None, None
        for line in block.splitlines():
            if line.startswith("event: "):
                ev = line[7:]
            elif line.startswith("data: "):
                data = json.loads(line[6:])
        if ev:
            out.append((ev, data))
    return out


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("MANAGER_TOKEN", TOKEN)
    monkeypatch.setenv("RATE_LIMIT_PER_MIN", "5")
    monkeypatch.setenv("MAX_MESSAGE_CHARS", "200")
    llm = ScriptedLLM([])
    kp = FakeKP(tmp_path / "kp")
    agent = Agent(llm=llm, catalog=FakeCatalog(), kb=FakeKB(), kp_builder=kp,
                  store=DialogStore(tmp_path / "d.sqlite"), log_dir=tmp_path / "logs")
    web = tmp_path / "web"
    web.mkdir()
    (web / "index.html").write_text("<html>shop</html>")
    app = create_app(agent=agent, web_dir=web)
    return TestClient(app), llm, agent


def chat(client, **body):
    if body.get("dialog_id") and "dialog_key" not in body:  # wave 7: strict keys; the widget keeps the key
        body["dialog_key"] = client.app.state.get_agent().store.dialog_key(body["dialog_id"])
    r = client.post("/api/chat", json=body)
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/event-stream")
    return parse_sse(r.text)


def pub(client, agent, did, **kw):
    """The public dialog view with the dialog key (read from the store, as the widget gets it from the stream)."""
    return client.get(f"/api/dialogs/{did}", params={"key": agent.store.dialog_key(did)}, **kw)


def test_health_and_static(setup):
    client, _, _ = setup
    assert client.get("/healthz").json()["ok"] is True
    assert "shop" in client.get("/").text


def test_chat_sse_flow_and_dialog(setup):
    client, llm, agent = setup
    llm.script += [
        [tool("pick_offer", line_id="kes-std", quantity=50, slots={"license_kind": "new"})],
        {"text": "Подобрал позицию, цена в карточке.", "cards": ["1002"], "quick_replies": ["Подготовить КП"],
         "sources": ["offer:1002"], "handoff": False},
    ]
    events = chat(client, message="KES стандартный, 50 узлов, новая", page_url="https://store.softline.ru/x")
    types = [e for e, _ in events]
    assert types[0] == "step" and types[-2:] == ["answer", "done"]
    step = [d for e, d in events if e == "step"][1]
    assert set(step) >= {"n", "tool", "args", "result_summary", "ms"}
    ans = dict(events)["answer"]
    assert ans["cards"][0]["price"] == "2650" and ans["sources"][0]["url"]
    done = dict(events)["done"]
    assert set(done["usage"]) >= {"calls", "tokens_in", "tokens_out", "cost_rub"}
    d = pub(client, agent, done['dialog_id']).json()
    assert d["messages"][0]["role"] == "user" and d["steps"] and d["slots"]["quantity"] == 50
    assert "draft" not in d.get("dialog", {})


def test_message_length_and_rate_limit(setup):
    client, llm, _ = setup
    assert client.post("/api/chat", json={"message": "x" * 500}).status_code == 413
    assert client.post("/api/chat", json={"message": "  "}).status_code == 422
    for _ in range(5):
        llm.script.append({"text": "Чем помочь?", "cards": [], "quick_replies": [], "sources": [], "handoff": False})
        assert client.post("/api/chat", json={"message": "привет"}).status_code == 200
    assert client.post("/api/chat", json={"message": "привет"}).status_code == 429


def test_manager_auth_queue_reply_stats(setup):
    client, llm, agent = setup
    llm.script += [[tool("handoff", reason="скидка", summary="хочет скидку 20%")],
                   {"text": "Передал менеджеру, он ответит здесь.", "cards": [], "quick_replies": [], "sources": [],
                    "handoff": True}]
    # «дайте скидку 20 %»: above the 5 % coupon, so a hand-off (shop owner's rule, wave 4); a plain «дайте скидку»
    # now gets the coupon with no hand-off
    did = dict(chat(client, message="дайте скидку 20 %"))["done"]["dialog_id"]
    assert client.get("/api/manager/queue").status_code == 401
    h = {"X-Manager-Token": TOKEN}
    q = client.get("/api/manager/queue", headers=h).json()
    assert q["dialogs"][0]["id"] == did and q["dialogs"][0]["handoff_reason"] == "скидка"
    full = client.get(f"/api/manager/dialogs/{did}", headers=h).json()
    assert "хочет скидку 20%" in full["dialog"]["handoff_summary"]
    r = client.post(f"/api/manager/dialogs/{did}/reply", headers=h, json={"text": "Скидку согласуем, пришлите ИНН"})
    assert r.status_code == 200
    msgs = pub(client, agent, did).json()["messages"]
    assert msgs[-1]["role"] == "manager"
    stats = client.get("/api/manager/stats", headers=h).json()
    assert stats["dialogs"] == 1 and stats["handoff_share"] == 1.0
    assert stats["handoff_codes"]["special_terms"] == 1
    assert client.get("/api/manager/dialogs", headers=h).json()["dialogs"][0]["id"] == did
    assert "items" in client.get("/api/manager/unanswered", headers=h).json()


def test_assist_mode_manager_sends_draft(setup):
    client, llm, agent = setup
    agent.mode = "assist"
    llm.script.append({"text": "Сколько пользователей?", "cards": [], "quick_replies": ["10", "50"],
                       "sources": [], "handoff": False})
    events = chat(client, message="нужен антивирус")
    assert dict(events)["answer"]["pending"] is True
    did = dict(events)["done"]["dialog_id"]
    h = {"X-Manager-Token": TOKEN}
    q = client.get("/api/manager/queue", headers=h).json()
    assert any(d["id"] == did and d["has_draft"] for d in q["dialogs"])
    client.post(f"/api/manager/dialogs/{did}/reply", headers=h, json={"send_draft": True})
    msgs = pub(client, agent, did).json()["messages"]
    assert msgs[-1]["role"] == "assistant" and msgs[-1]["content"] == "Сколько пользователей?"
    assert msgs[-1]["rendered"]["quick_replies"] == ["10", "50"]


def test_kp_file_and_approve(setup):
    client, llm, agent = setup
    llm.script += [
        [tool("pick_offer", line_id="kes-std", quantity=50, slots={"license_kind": "new"})],
        [tool("kp_draft", items=[{"offer_id": "1002", "quantity": 50}])],
        {"text": "Черновик КП готов, менеджер проверит его.", "cards": ["1002"], "quick_replies": [],
         "sources": [], "handoff": False},
    ]
    events = chat(client, message="да, оформите КП на KES 50 узлов")
    kp_url = dict(events)["answer"]["kp_url"]
    assert kp_url.startswith("/kp/")
    assert client.get(kp_url).status_code == 200  # the signed link of the answer
    assert client.get(kp_url.split("?")[0]).status_code == 403  # the bare path needs a key
    kp_id = kp_url.split("/")[-1].split("?")[0].removesuffix(".pdf")
    h = {"X-Manager-Token": TOKEN}
    assert any(k["id"] == kp_id for k in client.get("/api/manager/queue", headers=h).json()["kps"])
    assert client.post(f"/api/manager/kp/{kp_id}/approve", headers=h).json()["status"] == "approved"
    assert client.get("/kp/nope.pdf").status_code == 403


def test_cors_open(setup):
    client, _, _ = setup
    r = client.options("/api/chat", headers={"Origin": "https://example.com",
                                             "Access-Control-Request-Method": "POST"})
    assert r.headers.get("access-control-allow-origin") in ("*", "https://example.com")


# ---- wave 2
def test_public_dialog_is_masked_manager_sees_raw(setup):
    client, llm, agent = setup
    llm.script += [[tool("catalog_search", query="почта mail@x.ru")], {"text": "Сколько ящиков?", "cards": [],
                    "quick_replies": [], "sources": [], "handoff": False}]
    events = chat(client, message="почта, мой mail@x.ru")
    did = dict(events)["done"]["dialog_id"]
    assert [d for e, d in events if e == "step"][0]["dialog_id"] == did
    view = pub(client, agent, did).json()
    assert "mail@x.ru" not in json.dumps(view, ensure_ascii=False) and view["masked"] is True
    raw = client.get(f"/api/dialogs/{did}", headers={"X-Manager-Token": TOKEN}).json()
    assert raw["messages"][0]["content"] == "почта, мой mail@x.ru"


def test_rate_limit_uses_trusted_proxy_ip(setup, monkeypatch):
    client, llm, _ = setup
    monkeypatch.setenv("TRUST_PROXY", "1")
    for i in range(6):
        llm.script.append({"text": "Чем помочь?", "cards": [], "quick_replies": [], "sources": [], "handoff": False})
        r = client.post("/api/chat", json={"message": "привет"},
                        headers={"CF-Connecting-IP": f"10.0.0.{i}", "X-Forwarded-For": "1.1.1.1"})
        assert r.status_code == 200  # 6 different clients behind one proxy
    from app.api.main import client_ip

    class R:
        headers = {"x-forwarded-for": "5.5.5.5, 10.0.0.1"}
        client = type("C", (), {"host": "127.0.0.1"})()
    assert client_ip(R()) == "5.5.5.5"
    monkeypatch.setenv("TRUST_PROXY", "0")
    assert client_ip(R()) == "127.0.0.1"


def test_kb_miss_lands_in_unanswered_with_real_kb(tmp_path, monkeypatch):
    from app.kb.kb import KnowledgeBase
    monkeypatch.setenv("MANAGER_TOKEN", TOKEN)
    db = tmp_path / "d.sqlite"
    store = DialogStore(db)  # the store creates the table first, as in production
    llm = ScriptedLLM([[tool("kb_search", query="квантовый телепорт марсианский")],
                       {"text": "В базе знаний ответа нет, передаю менеджеру.", "cards": [], "quick_replies": [],
                        "sources": [], "handoff": True}])
    agent = Agent(llm=llm, catalog=FakeCatalog(), kb=KnowledgeBase(db_path=str(db)), kp_builder=FakeKP(tmp_path),
                  store=store, log_dir=tmp_path / "logs")
    web = tmp_path / "web"
    web.mkdir()
    client = TestClient(create_app(agent=agent, web_dir=web))
    events = chat(client, message="квантовый телепорт марсианский?")
    steps = [d for e, d in events if e == "step" and d["tool"] == "kb_search"]
    assert "сбой" not in steps[0]["result_summary"]
    items = client.get("/api/manager/unanswered", headers={"X-Manager-Token": TOKEN}).json()["items"]
    assert [i["question"] for i in items] == ["квантовый телепорт марсианский"]


def test_manager_reply_saved_to_kb_answers_next_dialog(setup):
    client, llm, agent = setup
    h = {"X-Manager-Token": TOKEN}
    llm.script += [[tool("handoff", reason="вопрос вне базы", summary="оплата картой физлица за ООО")],
                   {"text": "Передал менеджеру, он ответит здесь.", "cards": [], "quick_replies": [],
                    "sources": [], "handoff": True}]
    did = dict(chat(client, message="можно ли оплатить счёт ООО картой физлица?"))["done"]["dialog_id"]
    r = client.post(f"/api/manager/dialogs/{did}/reply", headers=h,
                    json={"text": "Нет, счёт ООО оплачивает только организация со своего счёта.", "save_to_kb": True,
                          "author": "Анна"})
    assert r.json()["kb_id"] == 1
    items = client.get("/api/manager/kb", headers=h).json()["items"]
    assert items[0]["author"] == "Анна" and items[0]["source"] == "manager"
    assert items[0]["question"] == "можно ли оплатить счёт ООО картой физлица?"
    llm.script += [[tool("kb_search", query="можно ли оплатить счёт ООО картой физлица")],
                   {"text": "Нет, счёт ООО оплачивает только организация со своего счёта.", "cards": [],
                    "quick_replies": [], "sources": ["kbm:1"], "handoff": False}]
    ans = dict(chat(client, message="Можно ли оплатить счёт для ООО картой физлица?"))["answer"]
    assert ans["sources"][0]["title"].startswith("ответ менеджера магазина от ")
    assert client.get("/api/manager/stats", headers=h).json()["kb_added"] == 1


def test_public_dialog_status(setup):
    """Wave 3: the public view says open | handoff | pending_manager | closed."""
    client, llm, agent = setup
    llm.script.append({"text": "Сколько пользователей?", "cards": [], "quick_replies": [], "sources": [],
                       "handoff": False})
    did = dict(chat(client, message="нужен антивирус"))["done"]["dialog_id"]
    assert pub(client, agent, did).json()["status"] == "open"
    agent.mode = "assist"
    llm.script.append({"text": "Сколько узлов?", "cards": [], "quick_replies": [], "sources": [], "handoff": False})
    chat(client, dialog_id=did, message="для офиса")
    assert pub(client, agent, did).json()["status"] == "pending_manager"
    agent.store.set_draft(did, None)
    agent.store.set_status(did, "handoff", reason="скидка")
    assert pub(client, agent, did).json()["status"] == "handoff"
    agent.store.set_status(did, "closed")
    assert pub(client, agent, did).json()["status"] == "closed"


def test_kp_adapter_passes_note_and_feed_price_date(tmp_path, monkeypatch):
    import sqlite3
    from datetime import date
    from decimal import Decimal

    from app.api import deps
    db = tmp_path / "c.sqlite"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
    con.commit()
    con.close()
    feed = tmp_path / "feed.xml"
    feed.write_text('<?xml version="1.0"?>\n<yml_catalog date="2026-11-25 14:12"><shop/></yml_catalog>')
    monkeypatch.setenv("FEED_PATH", str(feed))
    assert deps.catalog_price_date(str(db)) == date(2026, 11, 25)
    con = sqlite3.connect(db)
    con.execute("INSERT INTO meta VALUES ('feed_date', '2026-11-26 09:00')")
    con.commit()
    con.close()
    assert deps.catalog_price_date(str(db)) == date(2026, 11, 26)
    seen = {}

    def fake_build(items, **kw):
        seen["items"], seen["kw"] = items, kw
        return "x.pdf"

    monkeypatch.setattr(deps, "CATALOG_PATH", str(db))
    call = deps._kp_adapter(fake_build)
    call([{"article": "A1", "name": "Dr.Web 50 ПК", "quantity": 1, "price": Decimal("80818.40"),
           "note": "1 шт. (пакет на 50 мест)"}], None, "100%", "5 дней", date(2026, 12, 1))
    assert seen["items"][0].note == "1 шт. (пакет на 50 мест)"
    assert seen["kw"]["price_date"] == date(2026, 11, 26)
