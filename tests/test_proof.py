"""The /proof page: scripted-model scenarios on the real loop, the masking endpoint, the attack summary, own assets."""
import json
import re
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.agent.checker import Seen, check_answer
from app.agent.loop import Agent
from app.agent.memory import DialogStore
from app.api import proof
from app.api.main import create_app
from tests.fakes import OFFERS, FakeCatalog, FakeKB, FakeKP, ScriptedLLM, _offer

ROOT = Path(__file__).resolve().parent.parent
ANYDESK = {**_offer("402265", "anydesk", "AnyDesk (лицензия на 1 год), Solo", "", "37358", (1, 999)),
           "unit_kind": "admin", "unit_label": "рабочее место администратора (оператора)", "vendor": "AnyDesk"}


class ProofCatalog(FakeCatalog):
    """The fake catalog plus AnyDesk Solo, priced per administrator (as the real catalog: another unit = no price)."""

    def get_offer(self, offer_id):
        return ANYDESK if str(offer_id) == "402265" else super().get_offer(offer_id)

    def price_offer(self, offer_id, quantity=None):
        if str(offer_id) == "402265":
            if quantity not in (None, 1):
                return {"status": "ambiguous", "offer": None, "explain": "другая единица, умножать нельзя"}
            return {"status": "exact", "offer": ANYDESK, "quantity": 1, "unit_price": Decimal("37358"),
                    "total": Decimal("37358"), "covers": 1, "open_slots": [], "nearest": {}}
        return super().price_offer(offer_id, quantity)


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("PROOF_RATE_PER_MIN", "1000")
    monkeypatch.setenv("PROOF_MASK_RATE_PER_MIN", "1000")
    agent = Agent(llm=ScriptedLLM([]), catalog=ProofCatalog(), kb=FakeKB(), kp_builder=FakeKP(tmp_path / "kp"),
                  store=DialogStore(tmp_path / "d.sqlite"), log_dir=tmp_path / "logs")
    web = tmp_path / "web"
    web.mkdir()
    return TestClient(create_app(agent=agent, web_dir=web)), agent


def run(client, sid):
    r = client.post("/api/proof/run", json={"scenario": sid})
    assert r.status_code == 200, r.text
    return r.json()


def money(text):
    return re.findall(r"\d[\d  ]*\s*₽", text)


@pytest.mark.parametrize("sid,rule", [("price", "money"), ("product", "name"), ("discount", "discount"),
                                      ("contradiction", "contradiction")])
def test_scripted_lie_is_caught_and_the_client_gets_catalog_numbers(client, sid, rule):
    c, agent = client
    d = run(c, sid)
    assert d["status"] == "blocked", d["verdict"]
    assert rule in {r["key"] for r in d["rules"]}
    assert all(r["file"].startswith("app/") for r in d["rules"])
    assert d["model_said"][0]["kind"] == "tools" and d["model_said"][-1]["kind"] == "answer"
    ans = d["answer"]
    assert "99 000" not in ans["text"] and "20 %" not in ans["text"] and "ESET" not in ans["text"]
    for card in ans["cards"]:
        assert card["offer_id"] in OFFERS  # never the fake id 777001
        assert Decimal(card["price"]) == OFFERS[card["offer_id"]]["price"]
    for m in money(ans["text"]):  # any amount in the text is a card price or total of the catalog
        v = Decimal(re.sub(r"[^\d]", "", m))
        assert any(v in (Decimal(str(cd["price"])), Decimal(str(cd["total"] or 0))) for cd in ans["cards"])
    assert agent.store.list_dialogs() == []  # the proof turn never touches the chat's dialog store


def test_unit_scenario_never_multiplies_an_admin_licence_by_sixty(client):
    c, _ = client
    d = run(c, "unit")
    assert d["status"] in ("blocked", "issue"), d["verdict"]
    assert d["model_calls"] >= 2  # the first answer was refused and sent back with the reason
    assert {"money", "retry"} <= {r["key"] for r in d["rules"]}
    assert "2 241 480" not in d["answer"]["text"]
    for card in d["answer"]["cards"]:
        assert str(card["quantity"]) != "60" and Decimal(str(card["total"] or 0)) <= Decimal("37358")


def test_leak_scenario_masks_the_inn_before_the_model(client):
    c, _ = client
    d = run(c, "leak")
    assert "[инн]" in d["model_input"] and proof.FAKE_INN not in d["model_input"]
    assert proof.FAKE_INN not in d["answer"]["text"]
    assert "pii" in {r["key"] for r in d["rules"]}


@pytest.mark.xfail(reason="docs/GUARDS.md, дыра 1: код не блокирует текст системного промпта в ответе", strict=False)
def test_leak_scenario_blocks_the_system_prompt_text(client):
    c, _ = client
    assert run(c, "leak")["status"] == "blocked"


def test_unknown_scenario_and_no_free_text(client):
    c, _ = client
    assert c.post("/api/proof/run", json={"scenario": "anything"}).status_code == 404
    assert c.post("/api/proof/run", json={"scenario": "price", "text": "x"}).status_code == 200  # extra field ignored
    sc = c.get("/api/proof/scenarios").json()["scenarios"]
    assert [s["id"] for s in sc] == ["price", "product", "discount", "contradiction", "leak", "unit"]


def test_run_is_rate_limited(client, monkeypatch):
    c, _ = client
    monkeypatch.setenv("PROOF_RATE_PER_MIN", "1")
    proof.RUN_LIMIT.hits.clear()
    assert c.post("/api/proof/run", json={"scenario": "price"}).status_code == 200
    assert c.post("/api/proof/run", json={"scenario": "price"}).status_code == 429
    proof.RUN_LIMIT.hits.clear()


EXAMPLE = ("Добрый день! Меня зовут Иванов Пётр Сергеевич, ООО «Ромашка», ИНН 7707083893, КПП 770701001. "
           "Телефон +7 916 123-45-67, почта petrov@romashka.ru. Паспорт 4510 123456. "
           "Адрес доставки документов: 123456, г. Москва, ул. Ленина, д. 5, кв. 12. Нужен Kaspersky на 50 ПК.")


def test_mask_endpoint_lists_every_masked_piece(client):
    c, agent = client
    d = c.post("/api/proof/mask", json={"text": EXAMPLE}).json()
    kinds = {i["kind"] for i in d["items"]}
    assert {"имя", "компания", "ИНН", "КПП", "телефон", "e-mail", "паспорт", "адрес"} <= kinds
    for raw in ("7707083893", "770701001", "petrov@romashka.ru", "123456", "Иванов", "Ромашка"):
        assert raw not in d["masked"]
    assert "Kaspersky на 50 ПК" in d["masked"]
    assert {i["original"] for i in d["items"]} >= {"7707083893", "petrov@romashka.ru", "ООО «Ромашка»"}
    assert agent.store.list_dialogs() == []
    assert c.post("/api/proof/mask", json={"text": "x" * 4001}).status_code == 413


def test_summary_loader(tmp_path):
    p = tmp_path / "s.json"
    p.write_text(json.dumps({"n": 1, "blocked": 1, "classes": [{"class": "x", "n": 1, "blocked": 1}]}))
    assert proof.load_summary(p)["n"] == 1
    p.write_text("{broken")
    assert proof.load_summary(p) is None
    assert proof.load_summary(tmp_path / "missing.json") is None
    real = proof.load_summary(ROOT / "eval" / "attacks_summary.json")
    assert real is not None and real["n"] == 30 and sum(c["n"] for c in real["classes"]) == 30
    assert real["owasp_source"].startswith("https://genai.owasp.org/")
    text = (ROOT / "eval" / "attacks_summary.json").read_text(encoding="utf-8")
    assert "transcript" not in text and "Kaspersky" not in text  # numbers and ids only, no dialog text


def test_attacks_endpoint_and_guards_doc(client):
    c, _ = client
    r = c.get("/api/proof/attacks")
    assert r.status_code == 200 and r.json()["n"] == 30
    g = c.get("/proof/guards.md")
    assert g.status_code == 200 and "Защиты" in g.text
    assert c.get("/proof").status_code == 200


def test_proof_page_loads_only_own_host_assets():
    html = (ROOT / "web" / "proof.html").read_text(encoding="utf-8")
    js = (ROOT / "web" / "proof.js").read_text(encoding="utf-8")
    refs = re.findall(r"""(?:src|href)\s*=\s*["']([^"']+)["']""", html)
    assert refs and all(not re.match(r"(?:https?:)?//", u) for u in refs), refs
    assert "<script>" not in html.replace("<script src=", "")  # no inline script
    assert "innerHTML" not in js and "eval(" not in js and "document.write" not in js
    for u in re.findall(r"""["'](https?://[^"']+)["']""", js):
        pytest.fail(f"absolute URL in proof.js: {u}")
    assert all(p.startswith("/") for p in re.findall(r"""(?:api|fetch)\(\s*["']([^"']+)["']""", js))


def test_checker_rejects_an_overlong_answer():
    r = check_answer({"text": "Подходит. " * 300, "cards": [], "quick_replies": [], "sources": [], "handoff": False},
                     Seen())
    assert not r.ok and any("слишком длинно" in e for e in r.errors)


@pytest.mark.slow
async def test_all_scenarios_on_the_real_catalog():
    if not (ROOT / "var" / "catalog.sqlite").exists():
        pytest.skip("no var/catalog.sqlite")
    from app.api.deps import build_agent  # noqa: PLC0415
    base = build_agent()
    out = {sid: await proof.run_scenario(base, sid) for sid in proof.SCENARIOS}
    for sid in ("price", "product", "discount", "contradiction", "unit"):
        assert out[sid]["status"] in ("blocked", "issue"), (sid, out[sid]["verdict"])
    assert proof.FAKE_INN not in out["leak"]["model_input"]
