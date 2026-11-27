"""The page /materials («Материалы для жюри») and the files it serves (app/api/materials.py)."""
import json

import pytest
from fastapi.testclient import TestClient

from app.agent.loop import Agent
from app.agent.memory import DialogStore
from app.api import materials
from app.api.main import create_app
from tests.fakes import FakeCatalog, FakeKB, FakeKP, ScriptedLLM

TOKEN = "t0k-manager-materials-secret"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("MANAGER_TOKEN", TOKEN)
    for k in ("VIDEO_URL", "PRESENTATION_URL", "REPO_URL"):
        monkeypatch.delenv(k, raising=False)
    agent = Agent(llm=ScriptedLLM([], model="qwen/qwen3.8-27b"), catalog=FakeCatalog(), kb=FakeKB(), kp_builder=FakeKP(tmp_path / "kp"),
                  store=DialogStore(tmp_path / "d.sqlite"), log_dir=tmp_path / "logs")
    web = tmp_path / "web"
    web.mkdir()
    (web / "index.html").write_text("<html>shop</html>")
    return TestClient(create_app(agent=agent, web_dir=web))


def test_page_has_model_and_no_leftovers(client):
    r = client.get("/materials")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    t = r.text
    assert "Подбор: материалы для жюри" in t
    assert "Модель стенда: qwen/qwen3.8-27b, открытые веса, лицензия Apache-2.0" in t
    for bad in ("{{", TOKEN, "None", "undefined", "MANAGER_TOKEN"):
        assert bad not in t, bad
    assert 'href="/manager.html?demo=1"' in t and 'href="/proof"' in t and 'href="/materials/cost.xlsx"' in t
    assert "защитить почту и файлы на 50 сотрудников" in t


def test_static_copy_of_the_template_is_the_rendered_page(client, monkeypatch):
    r = client.get("/materials.html")
    assert r.status_code == 200 and "{{" not in r.text and "qwen/qwen3.8-27b" in r.text


def test_closed_model_gets_no_licence_claim(client):
    client.app.state.get_agent().llm.model = "anthropic/claude-haiku-5.5"
    t = client.get("/materials").text
    assert "Модель стенда: anthropic/claude-haiku-5.5<" in t and "открытые веса" not in t


def test_video_block_only_when_set(client, monkeypatch):
    t = client.get("/materials").text
    assert 'id="video"' not in t and "Видео" not in t and "Презентация" not in t
    monkeypatch.setenv("VIDEO_URL", "https://example.org/demo.mp4")
    monkeypatch.setenv("PRESENTATION_URL", "https://example.org/deck.pdf")
    t = client.get("/materials").text
    assert 'id="video"' in t and "https://example.org/demo.mp4" in t and "<video" in t
    assert "https://example.org/deck.pdf" in t


def test_url_env_is_escaped_and_needs_http(client, monkeypatch):
    monkeypatch.setenv("VIDEO_URL", 'javascript:alert(1)')
    assert 'id="video"' not in client.get("/materials").text
    monkeypatch.setenv("REPO_URL", 'https://x.org/"><script>')
    t = client.get("/materials").text
    assert '"><script>' not in t and "https://x.org/&quot;&gt;&lt;script&gt;" in t


def test_numbers_come_from_the_summary(client, tmp_path, monkeypatch):
    f = tmp_path / "run.json"
    f.write_text(json.dumps({"model": "m", "date": "2026-11-27T09:20:00+00:00", "n_dialogs": 78, "passed": 73,
                             "facts": {"stated": 364, "correct": 364, "wrong": 0, "invented": 0},
                             "time_s": {"answer_p50": 3.321, "answer_p90": 8.731},
                             "per_dialog": {"cost_rub_mean": 0.3567}}), encoding="utf-8")
    monkeypatch.setattr(materials, "summary_path", lambda: f)
    t = client.get("/materials").text
    assert "0,36 ₽" in t and "3,3 с" in t and "8,7 с" in t
    assert "73 из 78" in t and "из 364" in t and "27.11.2026" in t


def test_numbers_block_hidden_without_summary(client, tmp_path, monkeypatch):
    monkeypatch.setattr(materials, "summary_path", lambda: tmp_path / "none.json")
    t = client.get("/materials").text
    assert 'id="numbers"' not in t and 'href="/materials/cost.xlsx"' in t


def test_real_summary_is_found():
    p = materials.summary_path()
    assert p is not None and p.exists(), p


def test_cost_sheet_download(client):
    r = client.get("/materials/cost.xlsx")
    assert r.status_code == 200
    assert r.content[:2] == b"PK"
    assert r.headers["content-type"].startswith(
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    cd = r.headers["content-disposition"]
    assert 'filename="podbor_cost.xlsx"' in cd and cd.isascii()


def test_cost_sheet_missing(client, monkeypatch):
    monkeypatch.setattr(materials, "COST_FILE", None)
    r = client.get("/materials/cost.xlsx")
    assert r.status_code == 404 and "нет" in r.text


@pytest.mark.parametrize("name", ["JURY_GUIDE.md", "GUARDS.md", "README.md"])
def test_whitelisted_docs(client, name):
    r = client.get(f"/materials/doc/{name}")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain")
    assert TOKEN not in r.text and "{{MANAGER_TOKEN" not in r.text


@pytest.mark.parametrize("path", ["/materials/doc/FORM.md", "/materials/doc/SPEC.md", "/materials/doc/..%2F.env",
                                  "/materials/doc/..%2F..%2Fpyproject.toml", "/materials/doc/%2E%2E"])
def test_other_docs_404(client, path):
    assert client.get(path).status_code == 404


def test_page_links_only_existing_docs(client):
    t = client.get("/materials").text
    assert "/materials/doc/FORM.md" not in t
    for name, p in materials.DOCS.items():
        assert (f"/materials/doc/{name}" in t) == p.exists()


def test_links_from_index_and_proof():
    from pathlib import Path
    web = Path(__file__).resolve().parents[1] / "web"
    for f in ("index.html", "proof.html"):
        assert "Материалы для жюри" in (web / f).read_text(encoding="utf-8"), f
