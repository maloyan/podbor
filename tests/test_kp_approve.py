"""POST /api/manager/kp/{id}/approve rebuilds the PDF (same id, new ?v=): no draft line, the signature box says that
the manager signs and stamps; the client's history link opens the approved version and is marked kp_approved."""
from tests.test_kp_customer import BODY, TOKEN, make_kp, pdf_text, setup  # noqa: F401  (fixture)

H = {"X-Manager-Token": TOKEN}


def _served(client, url) -> bytes:
    r = client.get(url)
    assert r.status_code == 200, r.text
    return r.content


def _text(tmp_path, data: bytes) -> str:
    p = tmp_path / "served.pdf"
    p.write_bytes(data)
    return " ".join(pdf_text(p).split())


def test_approve_rebuilds_the_pdf(setup, tmp_path):
    client, llm, agent = setup
    did, kp_url = make_kp(client, llm)
    kp_id = kp_url.split("/")[-1].split("?")[0].removesuffix(".pdf")
    before = _text(tmp_path, _served(client, kp_url))
    assert "ЧЕРНОВИК" in before.upper()
    r = client.post(f"/api/manager/kp/{kp_id}/approve", headers=H).json()
    assert r["status"] == "approved" and r["rebuilt"] is True and "v=" in r["url"]
    assert r["url"].startswith(f"/kp/{kp_id}.pdf")
    after = _text(tmp_path, _served(client, r["url"]))
    assert "ЧЕРНОВИК" not in after.upper()
    assert "Подпись и печать ставит менеджер" in after
    # the client's history: the same КП link with ?v= and the approved mark
    key = agent.store.dialog_key(did)
    view = client.get(f"/api/dialogs/{did}", headers={"X-Dialog-Key": key}).json()
    kp_msgs = [m["rendered"] for m in view["messages"] if (m.get("rendered") or {}).get("kp_url")]
    assert kp_msgs and kp_msgs[-1]["kp_approved"] is True and "v=" in kp_msgs[-1]["kp_url"]
    assert "ЧЕРНОВИК" not in _text(tmp_path, _served(client, kp_msgs[-1]["kp_url"])).upper()


def test_approve_keeps_the_requisites(setup, tmp_path):
    client, llm, agent = setup
    did, kp_url = make_kp(client, llm)
    key = agent.store.dialog_key(did)
    assert client.post(f"/api/dialogs/{did}/kp/customer", json=BODY, headers={"X-Dialog-Key": key}).status_code == 200
    kp_id = kp_url.split("/")[-1].split("?")[0].removesuffix(".pdf")
    r = client.post(f"/api/manager/kp/{kp_id}/approve", headers=H).json()
    text = _text(tmp_path, _served(client, r["url"]))
    assert "ЧЕРНОВИК" not in text.upper() and "7707083893" in text and "Ромашка" in text


def test_unapproved_history_link_is_unchanged(setup):
    client, llm, agent = setup
    did, kp_url = make_kp(client, llm)
    view = client.get(f"/api/dialogs/{did}", headers={"X-Dialog-Key": agent.store.dialog_key(did)}).json()
    r = [m["rendered"] for m in view["messages"] if (m.get("rendered") or {}).get("kp_url")][-1]
    assert r["kp_url"] == kp_url and not r.get("kp_approved")
