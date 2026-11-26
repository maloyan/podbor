"""Static cache headers, /version, Telegram self-test, per-dialog key of the public dialog view."""
import json
import re

import pytest
from fastapi.testclient import TestClient

from app.agent.loop import Agent
from app.agent.memory import DialogStore
from app.agent.notify import TelegramNotifier
from app.api.main import create_app
from tests.fakes import FakeCatalog, FakeKB, FakeKP, ScriptedLLM

TOKEN = "t0k-manager"
ANSWER = {"text": "Чем помочь?", "cards": [], "quick_replies": [], "sources": [], "handoff": False}


class FakeTransport:
    def __init__(self, fail: Exception | None = None):
        self.calls, self.fail = [], fail

    async def __call__(self, url, payload, timeout):
        self.calls.append((url, payload))
        if self.fail:
            raise self.fail
        return {"ok": True}


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("MANAGER_TOKEN", TOKEN)
    monkeypatch.delenv("DIALOG_KEY_STRICT", raising=False)
    llm = ScriptedLLM([])
    agent = Agent(llm=llm, catalog=FakeCatalog(), kb=FakeKB(), kp_builder=FakeKP(tmp_path / "kp"),
                  store=DialogStore(tmp_path / "d.sqlite"), log_dir=tmp_path / "logs",
                  notifier=TelegramNotifier(None, None))
    web = tmp_path / "web"
    web.mkdir()
    for name in ("index.html", "manager.html"):
        (web / name).write_text("<html>shop</html>")
    for name in ("widget.js", "widget.css", "manager.js", "mock.js"):
        (web / name).write_text("/* x */")
    (web / "mock-kp.pdf").write_bytes(b"%PDF-1.4")
    return TestClient(create_app(agent=agent, web_dir=web)), llm, agent


def done_of(text: str) -> dict:
    for block in text.strip().split("\n\n"):
        if "event: done" in block:
            return json.loads(block.split("data: ", 1)[1])
    raise AssertionError(text)


def new_dialog(client, llm) -> str:
    llm.script.append(dict(ANSWER))
    r = client.post("/api/chat", json={"message": "привет"})
    assert r.status_code == 200
    return done_of(r.text)["dialog_id"]


# ---- K: static cache headers and /version
@pytest.mark.parametrize("path", ["/", "/index.html", "/manager.html", "/widget.js", "/widget.css", "/manager.js",
                                  "/mock.js"])
def test_static_no_cache(setup, path):
    client, _, _ = setup
    r = client.get(path)
    assert r.status_code == 200 and r.headers["cache-control"] == "no-cache"
    assert r.headers.get("etag") and r.headers.get("last-modified")
    r2 = client.get(path, headers={"If-None-Match": r.headers["etag"]})
    assert r2.status_code == 304 and r2.headers["cache-control"] == "no-cache"


def test_static_pdf_keeps_default_cache(setup):
    client, _, _ = setup
    assert "cache-control" not in client.get("/mock-kp.pdf").headers


def test_version(setup, monkeypatch):
    client, _, _ = setup
    monkeypatch.delenv("GIT_COMMIT", raising=False)
    monkeypatch.delenv("BUILT_AT", raising=False)
    from app.api import main
    monkeypatch.setattr(main, "_git_commit", lambda: None)  # wave 7: else the local git HEAD
    assert client.get("/version").json() == {"commit": "unknown", "built_at": None}
    monkeypatch.setenv("GIT_COMMIT", "abc123")
    monkeypatch.setenv("BUILT_AT", "2026-11-27T10:00:00Z")
    assert client.get("/version").json() == {"commit": "abc123", "built_at": "2026-11-27T10:00:00Z"}


# ---- L: Telegram self-test
def test_notify_test_needs_token(setup):
    client, _, _ = setup
    assert client.post("/api/manager/notify-test").status_code == 401


def test_notify_test_not_configured(setup):
    client, _, _ = setup
    r = client.post("/api/manager/notify-test", headers={"X-Manager-Token": TOKEN}).json()
    assert r == {"sent": False,
                 "reason": "not configured: TELEGRAM_BOT_TOKEN / TELEGRAM_MANAGER_CHAT_ID not set"}


def test_notify_test_sends_through_fake_transport(setup):
    client, _, agent = setup
    t = FakeTransport()
    agent.notifier = TelegramNotifier("123:abc", "42", transport=t)
    r = client.post("/api/manager/notify-test", headers={"X-Manager-Token": TOKEN}).json()
    assert r == {"sent": True, "reason": "ok"}
    url, payload = t.calls[0]
    assert payload == {"chat_id": "42", "text": "Проверка уведомлений стенда Подбор", "disable_web_page_preview": True}
    assert url.endswith("/bot123:abc/sendMessage")


def test_notify_test_send_failed(setup):
    client, _, agent = setup
    agent.notifier = TelegramNotifier("123:abc", "42", transport=FakeTransport(fail=TimeoutError()))
    r = client.post("/api/manager/notify-test", headers={"X-Manager-Token": TOKEN}).json()
    assert r == {"sent": False, "reason": "send failed: TimeoutError"}
    assert "123:abc" not in json.dumps(r)


# ---- I2: per-dialog key
def test_store_ids_and_keys(tmp_path):
    st = DialogStore(tmp_path / "d.sqlite")
    ids = {st.create() for _ in range(1000)}
    assert len(ids) == 1000 and all(re.fullmatch(r"[0-9a-f]{32}", i) for i in ids)
    did = next(iter(ids))
    key = st.dialog_key(did)
    assert key and len(key) >= 24 and st.dialog_key(did) == key
    assert st.check_key(did, key) and not st.check_key(did, key + "x") and not st.check_key(did, "")
    assert not st.check_key("nope", key) and st.dialog_key("nope") is None
    kp = st.add_kp(did, "/x.pdf", [])
    assert re.fullmatch(r"[0-9a-f]{32}", kp)  # wave 7: 128 bits


def test_old_row_gets_a_key(tmp_path):
    st = DialogStore(tmp_path / "d.sqlite")
    did = st.create("old1")
    st._exec("UPDATE dialogs SET dialog_key=NULL WHERE id=?", (did,))
    key = st.dialog_key(did)
    assert key and st.check_key(did, key) and st.dialog_key(did) == key


def test_public_dialog_needs_key(setup):
    client, llm, agent = setup
    did = new_dialog(client, llm)
    key = agent.store.dialog_key(did)
    assert client.get(f"/api/dialogs/{did}").status_code == 403
    assert client.get(f"/api/dialogs/{did}").json()["detail"] == "нет доступа к диалогу"
    assert client.get(f"/api/dialogs/{did}", params={"key": "wrong"}).status_code == 403
    assert client.get(f"/api/dialogs/{did}", params={"key": key}).status_code == 200
    assert client.get(f"/api/dialogs/{did}", headers={"X-Dialog-Key": key}).status_code == 200
    raw = client.get(f"/api/dialogs/{did}", headers={"X-Manager-Token": TOKEN})
    assert raw.status_code == 200 and raw.json()["masked"] is False


def test_unknown_dialog_403_public_404_manager(setup):
    client, _, _ = setup
    assert client.get("/api/dialogs/nope", params={"key": "k"}).status_code == 403
    assert client.get("/api/dialogs/nope").status_code == 403
    assert client.get("/api/dialogs/nope", headers={"X-Manager-Token": TOKEN}).status_code == 404


def test_operator_key_rules(setup, monkeypatch):
    client, llm, agent = setup
    did = new_dialog(client, llm)
    key = agent.store.dialog_key(did)
    assert client.post(f"/api/dialogs/{did}/operator", params={"key": "bad"}).status_code == 403
    assert client.post(f"/api/dialogs/{did}/operator", headers={"X-Dialog-Key": "bad"}).status_code == 403
    monkeypatch.setenv("DIALOG_KEY_STRICT", "1")
    assert client.post(f"/api/dialogs/{did}/operator").status_code == 403
    assert client.post(f"/api/dialogs/{did}/operator", headers={"X-Dialog-Key": key}).status_code == 200
    monkeypatch.setenv("DIALOG_KEY_STRICT", "0")
    assert client.post(f"/api/dialogs/{did}/operator").status_code == 200


def test_chat_key_rules(setup, monkeypatch):
    client, llm, agent = setup
    did = new_dialog(client, llm)
    key = agent.store.dialog_key(did)
    r = client.post("/api/chat", json={"dialog_id": did, "message": "ещё", "dialog_key": "wrong"})
    assert r.status_code == 403
    llm.script.append(dict(ANSWER))
    r = client.post("/api/chat", json={"dialog_id": did, "message": "ещё", "dialog_key": key})
    assert r.status_code == 200 and done_of(r.text)["dialog_id"] == did
    # wave 7: strict by default; DIALOG_KEY_STRICT=0 is the old loose mode
    assert client.post("/api/chat", json={"dialog_id": did, "message": "ещё"}).status_code == 403
    monkeypatch.setenv("DIALOG_KEY_STRICT", "0")
    llm.script.append(dict(ANSWER))
    r = client.post("/api/chat", json={"dialog_id": did, "message": "ещё"})
    assert r.status_code == 200 and done_of(r.text)["dialog_id"] == did


def test_chat_unknown_client_id_gets_a_new_server_id(setup):
    client, llm, agent = setup
    llm.script.append(dict(ANSWER))
    r = client.post("/api/chat", json={"dialog_id": "my-own-id", "message": "привет"})
    did = done_of(r.text)["dialog_id"]
    assert did != "my-own-id" and re.fullmatch(r"[0-9a-f]{32}", did)
    assert agent.store.get("my-own-id") is None
