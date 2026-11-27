"""Wave 13b: the model contour of a dialog (cloud | ru), «помог / не помог», buy clicks, «Вернуть агенту».
Fakes only, no network."""
import json

import pytest
from fastapi.testclient import TestClient

from app.agent.failover import FailoverLLM
from app.agent.llm import LLMError, LLMResponse, Usage
from app.agent.llm_contour import Contours
from app.agent.loop import Agent
from app.agent.memory import DialogStore
from app.api.main import create_app
from tests.fakes import FakeCatalog, FakeKB, FakeKP

TOKEN = "t0k-manager-w13b"
ANSWER = {"text": "Чем помочь?", "cards": [], "quick_replies": [], "sources": [], "handoff": False}


class Counting:
    """A model client that counts its calls; with `exc` it fails like a dead provider."""

    def __init__(self, model, exc=None):
        self.model, self.exc, self.calls = model, exc, 0

    async def chat(self, messages, tools=None, tool_choice=None, **kw):
        self.calls += 1
        if self.exc is not None:
            raise self.exc
        return LLMResponse(content=json.dumps(ANSWER, ensure_ascii=False), usage=Usage(100, 10, 0.0, "USD"),
                           model=self.model)


def build(tmp_path, monkeypatch, ru=None, cloud=None, key="1"):
    monkeypatch.setenv("MANAGER_TOKEN", TOKEN)
    monkeypatch.setenv("RATE_LIMIT_PER_MIN", "500")
    if key:
        monkeypatch.setenv("GIGACHAT_AUTH_KEY", key)
    else:
        monkeypatch.delenv("GIGACHAT_AUTH_KEY", raising=False)
    cloud = cloud or Counting("cloud-model")
    ru = ru or Counting("GigaChat-2-Max")
    agent = Agent(llm=cloud, catalog=FakeCatalog(), kb=FakeKB(), kp_builder=FakeKP(tmp_path / "kp"),
                  store=DialogStore(tmp_path / "d.sqlite"), log_dir=tmp_path / "logs")
    agent.contours = Contours(lambda: agent.llm, ru=FailoverLLM([("gigachat", ru)]))
    web = tmp_path / "web"
    web.mkdir()
    (web / "index.html").write_text("<html></html>")
    return TestClient(create_app(agent=agent, web_dir=web)), agent, cloud, ru


def sse(body):
    out = []
    for block in body.strip().split("\n\n"):
        ev = data = None
        for line in block.splitlines():
            if line.startswith("event: "):
                ev = line[7:]
            elif line.startswith("data: "):
                data = json.loads(line[6:])
        if ev:
            out.append((ev, data))
    return out


def say(client, agent, msg, did=None, **kw):
    body = {"message": msg, **kw}
    if did:
        body["dialog_id"] = did
        body["dialog_key"] = agent.store.dialog_key(did)
    r = client.post("/api/chat", json=body)
    assert r.status_code == 200, r.text
    ev = sse(r.text)
    return ev, dict(ev)["done"]


def test_default_is_cloud_and_stored_with_the_dialog(tmp_path, monkeypatch):
    client, agent, cloud, ru = build(tmp_path, monkeypatch)
    _, done = say(client, agent, "здравствуйте")
    assert done["contour"] == "cloud" and cloud.calls >= 1 and ru.calls == 0
    row = client.get(f"/api/dialogs/{done['dialog_id']}", params={"key": agent.store.dialog_key(done["dialog_id"])})
    assert row.json()["contour"]["contour"] == "cloud"


def test_ru_never_calls_the_cloud(tmp_path, monkeypatch):
    client, agent, cloud, ru = build(tmp_path, monkeypatch)
    _, done = say(client, agent, "здравствуйте", contour="ru")
    assert done["contour"] == "ru" and done["contour_label"] == "Россия" and done["contour_model"] == "GigaChat-2-Max"
    assert done["usage"]["provider"] == "gigachat"
    assert ru.calls >= 1 and cloud.calls == 0
    # a later message with another contour does not change the dialog
    _, done2 = say(client, agent, "ещё вопрос", did=done["dialog_id"], contour="cloud")
    assert done2["contour"] == "ru" and cloud.calls == 0


def test_ru_failure_goes_to_code_only_not_to_the_cloud(tmp_path, monkeypatch):
    ru = Counting("GigaChat-2-Max", exc=LLMError("HTTP 503: down"))
    client, agent, cloud, _ = build(tmp_path, monkeypatch, ru=ru)
    ev, done = say(client, agent, "здравствуйте, расскажите что-нибудь про вашу компанию", contour="ru")
    assert cloud.calls == 0 and ru.calls >= 1
    assert done["contour"] == "ru" and done.get("degraded") is True
    # the second turn: GigaChat is marked down by the breaker, the cloud is still never called
    say(client, agent, "и ещё вопрос про лицензии", did=done["dialog_id"])
    assert cloud.calls == 0


def test_cloud_dialog_does_not_touch_gigachat(tmp_path, monkeypatch):
    client, agent, cloud, ru = build(tmp_path, monkeypatch)
    say(client, agent, "здравствуйте", contour="cloud")
    assert cloud.calls >= 1 and ru.calls == 0


def test_default_contour_env(tmp_path, monkeypatch):
    monkeypatch.setenv("DEFAULT_CONTOUR", "ru")
    client, agent, cloud, ru = build(tmp_path, monkeypatch)
    _, done = say(client, agent, "здравствуйте")
    assert done["contour"] == "ru" and cloud.calls == 0 and ru.calls >= 1
    assert client.get("/healthz").json()["default_contour"] == "ru"


def test_unavailable_contour_falls_back_and_says_so(tmp_path, monkeypatch):
    agent_client, agent, cloud, ru = build(tmp_path, monkeypatch, key="")
    agent.contours._ru = None  # no key, no GigaChat client: `ru` is not offered
    h = agent_client.get("/healthz").json()
    assert [c["name"] for c in h["contours"]] == ["cloud"] and h["contours"][0]["model"] == "cloud-model"
    _, done = say(agent_client, agent, "здравствуйте", contour="ru")
    assert done["contour"] == "cloud" and "недоступен" in done["contour_note"] and ru.calls == 0


def test_healthz_lists_both_contours_with_models(tmp_path, monkeypatch):
    client, *_ = build(tmp_path, monkeypatch)
    h = client.get("/healthz").json()
    assert {c["name"]: c["model"] for c in h["contours"]} == {"cloud": "cloud-model", "ru": "GigaChat-2-Max"}
    assert h["default_contour"] == "cloud"


def test_manager_sees_contour_in_card_csv_and_stats(tmp_path, monkeypatch):
    client, agent, *_ = build(tmp_path, monkeypatch)
    _, d1 = say(client, agent, "здравствуйте", contour="ru")
    _, d2 = say(client, agent, "добрый день")
    hdr = {"x-manager-token": TOKEN}
    card = client.get(f"/api/manager/dialogs/{d1['dialog_id']}", headers=hdr).json()
    assert card["dialog"]["contour"] == "ru"
    rows = {r["id"]: r for r in client.get("/api/manager/dialogs", headers=hdr).json()["dialogs"]}
    assert rows[d1["dialog_id"]]["contour"] == "ru" and rows[d2["dialog_id"]]["contour"] == "cloud"
    csv_text = client.get("/api/manager/export.csv", headers=hdr).text
    head, *body = csv_text.lstrip("﻿").splitlines()
    i = head.split(";").index("contour")
    assert {r.split(";")[i] for r in body if r} == {"ru", "cloud"}
    st = client.get("/api/manager/stats", headers=hdr).json()
    assert {c["name"]: c["dialogs"] for c in st["contours"]} == {"cloud": 1, "ru": 1}


def test_feedback_and_buy_click(tmp_path, monkeypatch):
    client, agent, *_ = build(tmp_path, monkeypatch)
    _, done = say(client, agent, "здравствуйте")
    did, key = done["dialog_id"], agent.store.dialog_key(done["dialog_id"])
    assert done["answer_ts"]
    r = client.post(f"/api/dialogs/{did}/feedback", json={"ts": done["answer_ts"], "helpful": False, "dialog_key": key})
    assert r.status_code == 200
    assert client.post(f"/api/dialogs/{did}/feedback", json={"ts": 1.0, "helpful": True, "dialog_key": key}
                       ).status_code == 404
    assert client.post(f"/api/dialogs/{did}/feedback", json={"ts": done["answer_ts"], "helpful": True,
                                                              "dialog_key": "wrong"}).status_code == 403
    assert client.post(f"/api/dialogs/{did}/buy-click", json={"offer_id": "1002", "dialog_key": key}).status_code == 200
    assert client.post(f"/api/dialogs/{did}/buy-click", json={"offer_id": "1002"}).status_code == 403
    pub = client.get(f"/api/dialogs/{did}", params={"key": key}).json()
    assert pub["feedback"] == [{"ts": pytest.approx(done["answer_ts"]), "helpful": False}]
    hdr = {"x-manager-token": TOKEN}
    st = client.get("/api/manager/stats", headers=hdr).json()
    assert st["not_helpful"] == 1 and st["helpful"] == 0 and st["buy_clicks"] == 1
    probs = client.get("/api/manager/problems", headers=hdr).json()
    rules = [p["rules"] for p in probs["items"] if p["dialog_id"] == did]
    assert rules and any(x["label"] == "клиент отметил: не помог" for x in rules[0])
    # the click can change: «помог» replaces «не помог»
    client.post(f"/api/dialogs/{did}/feedback", json={"ts": done["answer_ts"], "helpful": True, "dialog_key": key})
    st = client.get("/api/manager/stats", headers=hdr).json()
    assert st["helpful"] == 1 and st["not_helpful"] == 0


def test_return_to_agent_endpoint_answers_again(tmp_path, monkeypatch):
    client, agent, cloud, _ = build(tmp_path, monkeypatch)
    hdr = {"x-manager-token": TOKEN, "x-manager-name": "Anna"}
    _, done = say(client, agent, "здравствуйте")
    did = done["dialog_id"]
    assert client.post(f"/api/manager/dialogs/{did}/claim", headers=hdr).status_code == 200
    r = client.post(f"/api/manager/dialogs/{did}/return", headers=hdr)
    assert r.status_code == 200 and r.json()["returned_to_agent"] is True
    before = cloud.calls
    say(client, agent, "и ещё вопрос", did=did)
    assert cloud.calls > before
    pub = client.get(f"/api/dialogs/{did}", params={"key": agent.store.dialog_key(did)}).json()
    assert pub["status"] == "open"


def test_gigachat_chat_accepts_the_reasoning_hint():
    """The loop passes `reasoning` to a chain; a GigaChat client behind a gate must not fail on it."""
    import inspect

    from app.agent.llm_gigachat import GigaChatClient
    assert "reasoning" in inspect.signature(GigaChatClient.chat).parameters
