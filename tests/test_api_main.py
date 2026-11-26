import json

import pytest
from fastapi.testclient import TestClient

from app.agent.loop import Agent
from app.agent.memory import DialogStore
from app.api.main import create_app
from tests.fakes import FakeCatalog, FakeKB, FakeKP, ScriptedLLM, tool

TOKEN = "t0k"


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
    r = client.post("/api/chat", json=body)
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/event-stream")
    return parse_sse(r.text)


def test_health_and_static(setup):
    client, _, _ = setup
    assert client.get("/healthz").json()["ok"] is True
    assert "shop" in client.get("/").text


def test_chat_sse_flow_and_dialog(setup):
    client, llm, _ = setup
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
    d = client.get(f"/api/dialogs/{done['dialog_id']}").json()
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
    did = dict(chat(client, message="дайте скидку"))["done"]["dialog_id"]
    assert client.get("/api/manager/queue").status_code == 401
    h = {"X-Manager-Token": TOKEN}
    q = client.get("/api/manager/queue", headers=h).json()
    assert q["dialogs"][0]["id"] == did and q["dialogs"][0]["handoff_reason"] == "скидка"
    full = client.get(f"/api/manager/dialogs/{did}", headers=h).json()
    assert full["dialog"]["handoff_summary"] == "хочет скидку 20%"
    r = client.post(f"/api/manager/dialogs/{did}/reply", headers=h, json={"text": "Скидку согласуем, пришлите ИНН"})
    assert r.status_code == 200
    msgs = client.get(f"/api/dialogs/{did}").json()["messages"]
    assert msgs[-1]["role"] == "manager"
    stats = client.get("/api/manager/stats", headers=h).json()
    assert stats["dialogs"] == 1 and stats["handoff_share"] == 1.0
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
    msgs = client.get(f"/api/dialogs/{did}").json()["messages"]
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
    assert client.get(kp_url).status_code == 200
    kp_id = kp_url.split("/")[-1].removesuffix(".pdf")
    h = {"X-Manager-Token": TOKEN}
    assert any(k["id"] == kp_id for k in client.get("/api/manager/queue", headers=h).json()["kps"])
    assert client.post(f"/api/manager/kp/{kp_id}/approve", headers=h).json()["status"] == "approved"
    assert client.get("/kp/nope.pdf").status_code == 404


def test_cors_open(setup):
    client, _, _ = setup
    r = client.options("/api/chat", headers={"Origin": "https://example.com",
                                             "Access-Control-Request-Method": "POST"})
    assert r.headers.get("access-control-allow-origin") in ("*", "https://example.com")
