"""Wave 7, API security: strict per-dialog keys (item 7), КП files behind a key or a signed link (item 3),
manager token rules (item 4)."""
import json
import re

import pytest

from tests.test_api_ops import ANSWER, TOKEN, done_of, new_dialog, setup  # noqa: F401  (fixture)


def events(text: str) -> list[dict]:
    out = []
    for block in text.strip().split("\n\n"):
        if block.startswith("event:"):
            out.append(json.loads(block.split("data: ", 1)[1]))
    return out


# ---------------------------------------------------------------- 7. strict keys by default

def test_chat_to_an_existing_dialog_needs_its_key(setup):
    client, llm, agent = setup
    did = new_dialog(client, llm)
    key = agent.store.dialog_key(did)
    assert client.post("/api/chat", json={"dialog_id": did, "message": "ещё"}).status_code == 403
    assert client.post("/api/chat", json={"dialog_id": did, "message": "ещё", "dialog_key": "wrong"}).status_code == 403
    llm.script.append(dict(ANSWER))
    r = client.post("/api/chat", json={"dialog_id": did, "message": "ещё", "dialog_key": key})
    assert r.status_code == 200 and done_of(r.text)["dialog_id"] == did
    # the key goes out only in the stream that created the dialog, never later
    assert key not in r.text and all(not e.get("dialog_key") for e in events(r.text))


def test_the_creating_stream_carries_the_key(setup):
    client, llm, agent = setup
    llm.script.append(dict(ANSWER))
    r = client.post("/api/chat", json={"message": "привет"})
    ev = events(r.text)
    did = done_of(r.text)["dialog_id"]
    assert ev[0]["dialog_key"] == agent.store.dialog_key(did)


def test_operator_call_needs_the_key(setup):
    client, llm, agent = setup
    did = new_dialog(client, llm)
    key = agent.store.dialog_key(did)
    assert client.post(f"/api/dialogs/{did}/operator").status_code == 403
    assert client.post(f"/api/dialogs/{did}/operator", headers={"X-Dialog-Key": "bad"}).status_code == 403
    r = client.post(f"/api/dialogs/{did}/operator", headers={"X-Dialog-Key": key})
    assert r.status_code == 200 and key not in r.text


def test_dialog_read_and_kp_customer_need_the_key(setup):
    client, llm, agent = setup
    did = new_dialog(client, llm)
    key = agent.store.dialog_key(did)
    assert client.get(f"/api/dialogs/{did}").status_code == 403
    assert client.get(f"/api/dialogs/{did}", params={"key": "bad"}).status_code == 403
    r = client.get(f"/api/dialogs/{did}", params={"key": key})
    assert r.status_code == 200 and key not in r.text
    from tests.test_kp_customer import BODY as body
    assert client.post(f"/api/dialogs/{did}/kp/customer", json=body).status_code == 403
    assert client.post(f"/api/dialogs/{did}/kp/customer", json=body, headers={"X-Dialog-Key": "bad"}).status_code == 403
    # right key, no КП yet: 409 (not 403)
    assert client.post(f"/api/dialogs/{did}/kp/customer", json=body, headers={"X-Dialog-Key": key}).status_code == 409


# ---------------------------------------------------------------- 3. КП files

def _kp(agent, tmp_path, did):
    pdf = tmp_path / "kp.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    kp_id = agent.store.add_kp(did, str(pdf), [{"offer_id": "1002", "quantity": 1}])
    return kp_id


def test_kp_id_has_128_bits(setup, tmp_path):
    client, llm, agent = setup
    did = new_dialog(client, llm)
    assert re.fullmatch(r"[0-9a-f]{32}", _kp(agent, tmp_path, did))


def test_kp_file_needs_the_owner_key_or_a_signed_link(setup, tmp_path):
    client, llm, agent = setup
    did = new_dialog(client, llm)
    other = new_dialog(client, llm)
    kp_id = _kp(agent, tmp_path, did)
    url = f"/kp/{kp_id}.pdf"
    no = client.get(url)
    assert no.status_code == 403 and "КП" not in no.json()["detail"]
    assert client.get(url, params={"key": agent.store.dialog_key(other)}).status_code == 403
    ok = client.get(url, params={"key": agent.store.dialog_key(did)})
    assert ok.status_code == 200 and ok.content.startswith(b"%PDF")
    assert client.get(url, headers={"X-Dialog-Key": agent.store.dialog_key(did)}).status_code == 200
    assert client.get(url, headers={"X-Manager-Token": TOKEN}).status_code == 200
    link = agent.store.kp_url(kp_id)
    assert link.startswith(url + "?t=")
    assert client.get(link).status_code == 200
    assert client.get(url, params={"t": "x" * 22}).status_code == 403
    # an unknown id answers the same 403: no hint whether the file exists
    assert client.get("/kp/" + "0" * 32 + ".pdf").json() == no.json()
    assert client.get("/kp/abcdef.pdf").status_code == 403


def test_kp_file_is_rate_limited(setup, tmp_path, monkeypatch):
    client, llm, agent = setup
    monkeypatch.setenv("KP_RATE_LIMIT_PER_MIN", "3")
    codes = [client.get("/kp/" + "0" * 32 + ".pdf").status_code for _ in range(5)]
    assert codes[:3] == [403, 403, 403] and codes[-1] == 429


# ---------------------------------------------------------------- 4. manager token

@pytest.mark.parametrize("token", ["", "change-me", "short7x"])
def test_weak_manager_token_turns_the_manager_screen_off(setup, monkeypatch, token):
    client, _, _ = setup
    monkeypatch.setenv("MANAGER_TOKEN", token)
    r = client.get("/api/manager/queue", headers={"X-Manager-Token": token or "x"})
    assert r.status_code == 503 and "экран менеджера выключен" in r.json()["detail"]
    assert client.get("/healthz").json()["manager"] == "off"


def test_good_manager_token(setup, monkeypatch):
    client, _, _ = setup
    monkeypatch.setenv("MANAGER_TOKEN", "demo-manager")
    assert client.get("/api/manager/queue", headers={"X-Manager-Token": "demo-manager"}).status_code == 200
    assert client.get("/api/manager/queue", headers={"X-Manager-Token": "demo-managex"}).status_code == 401
    assert client.get("/healthz").json()["manager"] == "on"


# ---------------------------------------------------------------- 19. requisites typed in the chat

def test_requisites_in_the_chat_are_stored_by_code_and_never_reach_the_model(tmp_path, monkeypatch):
    from tests.test_kp_customer import INN10, KPP, make_kp, pdf_text, sse
    client, llm, agent = _kp_setup(tmp_path, monkeypatch)
    did, kp_url = make_kp(client, llm)
    first = agent.store.messages(did)[-1]
    assert "ИНН" in first["content"] and "КПП" in first["content"]  # the КП answer asks for the requisites
    key = agent.store.dialog_key(did)
    n_calls = len(llm.seen)
    msg = f"Наши реквизиты: ООО «Ромашка», ИНН {INN10}, КПП {KPP}"
    ev = sse(client.post("/api/chat", json={"dialog_id": did, "dialog_key": key, "message": msg}).text)
    assert len(llm.seen) == n_calls  # stored by code, no model call
    a = ev["answer"]
    assert "Заказчик" in a["text"] and INN10 not in a["text"] and a["kp_url"]
    from app.api import kp_customer
    c = kp_customer.get_customer(agent.store, did)
    assert c["inn"] == INN10 and c["kpp"] == KPP and c["company"] == "ООО «Ромашка»"
    pdf = client.get(a["kp_url"])
    assert pdf.status_code == 200
    path = agent.store.db.execute("SELECT path FROM kp_rebuilt").fetchone()[0]
    assert "Заказчик: ООО «Ромашка», ИНН 7707083893, КПП 773601001" in " ".join(pdf_text(path).split())
    # a later model turn: no request holds the digits
    llm.script.append(dict(ANSWER))
    client.post("/api/chat", json={"dialog_id": did, "dialog_key": key, "message": "спасибо, а доставка какая?"})
    dump = json.dumps(llm.seen, ensure_ascii=False)
    assert INN10 not in dump and KPP not in dump


def _kp_setup(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app.agent.loop import Agent
    from app.agent.memory import DialogStore
    from app.api import deps
    from app.api.main import create_app
    from app.kp.kp import build_kp
    from tests.fakes import FakeCatalog, FakeKB, ScriptedLLM
    from tests.test_kp_customer import TOKEN as KT
    monkeypatch.setenv("MANAGER_TOKEN", KT)
    monkeypatch.setenv("RATE_LIMIT_PER_MIN", "100")
    monkeypatch.setattr(deps, "KP_DIR", str(tmp_path / "kp"))
    llm = ScriptedLLM([])
    agent = Agent(llm=llm, catalog=FakeCatalog(), kb=FakeKB(), kp_builder=deps._kp_adapter(build_kp),
                  store=DialogStore(tmp_path / "d.sqlite"), log_dir=tmp_path / "logs")
    web = tmp_path / "web"
    web.mkdir()
    (web / "index.html").write_text("<html>shop</html>")
    return TestClient(create_app(agent=agent, web_dir=web)), llm, agent
