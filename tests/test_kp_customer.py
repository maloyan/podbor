"""Customer requisites of the КП draft (organizer, 11-26: «поля для КП нужны те же что и для оформления заказа
(ИНН, КПП, название компании) - используется для графы Заказчик»)."""
import json

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader

from app.agent.loop import Agent
from app.agent.memory import DialogStore
from app.api import deps
from app.api.main import create_app
from app.kp.kp import KPItem, build_kp
from app.kp.requisites import customer_line, inn_error, kpp_error, validate
from tests.fakes import FakeCatalog, FakeKB, ScriptedLLM, tool

TOKEN = "t0k-manager"
INN10 = "7707083893"      # well-known valid legal-entity ИНН
INN12 = "500100732259"    # well-known valid ИП ИНН
KPP = "773601001"


def pdf_text(path) -> str:
    return " ".join((p.extract_text() or "") for p in PdfReader(str(path)).pages)


# ---------- checksums ----------
def test_inn_valid_10_and_12():
    assert inn_error(INN10) is None
    assert inn_error(INN12) is None


@pytest.mark.parametrize("bad", ["7707083894", "500100732258", "500100732269"])
def test_inn_wrong_checksum(bad):
    assert "контрольн" in inn_error(bad)


@pytest.mark.parametrize("bad", ["770708389", "77070838931", "1234567890123", "", "77070838a3"])
def test_inn_wrong_length_or_chars(bad):
    err = inn_error(bad)
    assert err and ("10 или 12 цифр" in err or "Укажите ИНН" in err)


def test_kpp_rules():
    assert kpp_error(KPP) is None
    assert kpp_error("7736AB001") is None
    assert kpp_error("77360100") and kpp_error("ABCD01001") and kpp_error("")


def test_validate_fields():
    req, errs = validate("  ООО «Ромашка»  ", " 7707 083 893 ", "773601001")
    assert errs == {} and req == {"company": "ООО «Ромашка»", "inn": INN10, "kpp": KPP}
    # ИП: КПП is not needed and is dropped
    req, errs = validate("ИП Иванов И. И.", INN12, "")
    assert errs == {} and req["kpp"] is None
    _, errs = validate("Р", "7707083894", "1")
    assert set(errs) == {"company", "inn", "kpp"}
    assert customer_line({"company": "ООО «Ромашка»", "inn": INN10, "kpp": KPP}) == \
        "Заказчик: ООО «Ромашка», ИНН 7707083893, КПП 773601001"
    assert customer_line({"company": "ИП Иванов", "inn": INN12, "kpp": None}) == "Заказчик: ИП Иванов, ИНН 500100732259"


def test_pdf_has_customer_row(tmp_path):
    item = KPItem(article="KL4863RAQFS", name="Kaspersky Endpoint Security", quantity=50, unit_price="2715.30")
    res = build_kp([item], client_name=None, payment_terms="100% предоплата", delivery_term=None, valid_until=None,
                   out_dir=str(tmp_path), customer={"company": "ООО «Ромашка»", "inn": INN10, "kpp": KPP})
    text = " ".join(pdf_text(res.path).split())
    # the template's own label «Куда:» with the requisites (the screens keep «Заказчик»)
    assert "Куда: ООО «Ромашка», ИНН 7707083893, КПП 773601001" in text and "Заказчик:" not in text
    plain = build_kp([item], client_name=None, payment_terms=None, delivery_term=None, valid_until=None,
                     out_dir=str(tmp_path))
    assert "Куда:" in pdf_text(plain.path) and "Заказчик:" not in pdf_text(plain.path)


# ---------- endpoint ----------
@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("MANAGER_TOKEN", TOKEN)
    monkeypatch.setenv("RATE_LIMIT_PER_MIN", "100")
    monkeypatch.setattr(deps, "KP_DIR", str(tmp_path / "kp"))
    monkeypatch.setattr(deps, "CATALOG_PATH", str(tmp_path / "no_catalog.sqlite"))
    llm = ScriptedLLM([])
    agent = Agent(llm=llm, catalog=FakeCatalog(), kb=FakeKB(), kp_builder=deps._kp_adapter(build_kp),
                  store=DialogStore(tmp_path / "d.sqlite"), log_dir=tmp_path / "logs")
    web = tmp_path / "web"
    web.mkdir()
    (web / "index.html").write_text("<html>shop</html>")
    return TestClient(create_app(agent=agent, web_dir=web)), llm, agent


def sse(body: str) -> dict:
    out = {}
    for block in body.strip().split("\n\n"):
        ev = data = None
        for line in block.splitlines():
            if line.startswith("event: "):
                ev = line[7:]
            elif line.startswith("data: "):
                data = json.loads(line[6:])
        if ev:
            out[ev] = data
    return out


def make_kp(client, llm) -> tuple[str, str]:
    llm.script += [
        [tool("pick_offer", line_id="kes-std", quantity=50, slots={"license_kind": "new"})],
        [tool("kp_draft", items=[{"offer_id": "1002", "quantity": 50}])],
        {"text": "Черновик КП готов, менеджер проверит его.", "cards": ["1002"], "quick_replies": [],
         "sources": [], "handoff": False},
    ]
    ev = sse(client.post("/api/chat", json={"message": "да, оформите КП на KES 50 узлов"}).text)
    return ev["done"]["dialog_id"], ev["answer"]["kp_url"]


BODY = {"company": "ООО «Ромашка»", "inn": INN10, "kpp": KPP}


def test_endpoint_auth_validation_and_pdf(setup):
    client, llm, agent = setup
    did, kp_url = make_kp(client, llm)
    key = agent.store.dialog_key(did)
    url = f"/api/dialogs/{did}/kp/customer"
    assert client.post(url, json=BODY).status_code == 403                       # no key
    assert client.post(url, json=BODY, headers={"X-Dialog-Key": "wrong"}).status_code == 403
    assert client.post("/api/dialogs/nope/kp/customer", json=BODY, headers={"X-Dialog-Key": key}).status_code == 403
    bad = client.post(url, json={"company": "Р", "inn": "7707083894", "kpp": "1"}, headers={"X-Dialog-Key": key})
    assert bad.status_code == 422 and set(bad.json()["detail"]["errors"]) == {"company", "inn", "kpp"}
    r = client.post(url, json=BODY, headers={"X-Dialog-Key": key})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["customer"] == BODY and out["customer_line"].startswith("Заказчик: ООО «Ромашка»")
    assert out["kp_url"].startswith(kp_url.removesuffix(".pdf")) and "v=" in out["kp_url"]
    pdf = client.get(out["kp_url"])
    assert pdf.status_code == 200
    path = agent.store.db.execute("SELECT path FROM kp_rebuilt").fetchone()[0]
    assert "Куда: ООО «Ромашка», ИНН 7707083893, КПП 773601001" in " ".join(pdf_text(path).split())
    # the public view (with the key) gives the requisites back for a reload; the manager view too
    view = client.get(f"/api/dialogs/{did}", headers={"X-Dialog-Key": key}).json()
    assert view["kp_customer"]["inn"] == INN10
    mv = client.get(f"/api/manager/dialogs/{did}", headers={"X-Manager-Token": TOKEN}).json()
    assert mv["kp_customer"]["company"] == "ООО «Ромашка»" and mv["kp"]["url"].startswith("/kp/")


def test_manager_edits_requisites(setup):
    client, llm, agent = setup
    did, _ = make_kp(client, llm)
    url = f"/api/manager/dialogs/{did}/kp/customer"
    assert client.post(url, json=BODY).status_code == 401
    r = client.post(url, json={"company": "ИП Иванов", "inn": INN12, "kpp": "123"},
                    headers={"X-Manager-Token": TOKEN})
    assert r.status_code == 200 and r.json()["customer"]["kpp"] is None  # ИП: КПП dropped, not validated
    assert client.post(url, json={**BODY, "inn": "12"}, headers={"X-Manager-Token": TOKEN}).status_code == 422


def test_no_kp_yet_gives_409(setup):
    client, llm, agent = setup
    did = agent.store.create()
    r = client.post(f"/api/dialogs/{did}/kp/customer", json=BODY,
                    headers={"X-Dialog-Key": agent.store.dialog_key(did)})
    assert r.status_code == 409


def test_requisites_never_reach_the_model(setup):
    """152-ФЗ rule of the task owner: the requisites stay in the server store, the model never sees them."""
    client, llm, agent = setup
    did, _ = make_kp(client, llm)
    key = agent.store.dialog_key(did)
    assert client.post(f"/api/dialogs/{did}/kp/customer", json=BODY, headers={"X-Dialog-Key": key}).status_code == 200
    llm.script += [{"text": "Срок поставки уточнит менеджер.", "cards": [], "quick_replies": [], "sources": [],
                    "handoff": False}]
    r = client.post("/api/chat", json={"dialog_id": did, "dialog_key": key, "message": "какой срок поставки?"})
    assert r.status_code == 200
    seen = json.dumps(llm.seen, ensure_ascii=False)
    assert len(llm.seen) >= 3
    for secret in (INN10, KPP, "Ромашка"):
        assert secret not in seen
    # and nothing of it went to the step log or the messages either
    dump = json.dumps([agent.store.steps(did), agent.store.messages(did)], ensure_ascii=False, default=str)
    assert INN10 not in dump and KPP not in dump


def test_pack_note_not_wrapped_twice(tmp_path):
    """tools.kp_rows sends the note as «1 шт. (пакет на 50 ПК)»: the PDF shows it once."""
    item = KPItem(article="LBW-BC-12M-50-A3", name="Доктор Веб", quantity=1, unit_price="80818.40",
                  note="1 шт. (пакет на 50 ПК)")
    res = build_kp([item], client_name=None, payment_terms=None, delivery_term=None, valid_until=None,
                   out_dir=str(tmp_path))
    text = " ".join(pdf_text(res.path).split())
    assert "1 шт. (пакет на 50 ПК)" in text and "1 шт. (1 шт." not in text


def test_queue_rows_carry_the_client_question(setup):
    client, llm, agent = setup
    did = agent.store.create()
    agent.store.add_message(did, "user", "почта, мой mail@x.ru, нужен SolarWinds")
    agent.store.set_status(did, "handoff", code="no_price")
    h = {"X-Manager-Token": TOKEN}
    row = [d for d in client.get("/api/manager/queue", headers=h).json()["dialogs"] if d["id"] == did][0]
    assert "SolarWinds" in row["question"] and "mail@x.ru" not in row["question"]  # masked
    assert any(d.get("question") for d in client.get("/api/manager/dialogs", headers=h).json()["dialogs"])


def test_web_files_wire_the_requisites_form():
    from pathlib import Path
    w = Path("web/widget.js").read_text()
    assert "/kp/customer" in w and "Реквизиты для КП" in w and "Добавить в КП" in w
    assert "[2, 4, 10, 3, 5, 9, 4, 6, 8]" in w and "d.kp_customer" in w   # same checksum as app/kp/requisites.py
    m = Path("web/manager.js").read_text()
    assert '/kp/customer"' in m and "Реквизиты заказчика не указаны" in m and "item-q" in m
    mock = Path("web/mock.js").read_text()
    assert "kpCustomer: kpCustomer" in mock and "kp_customer" in mock and "is_russian: true" in mock
