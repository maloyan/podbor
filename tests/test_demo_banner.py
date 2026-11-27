"""Organizer's conditions for a stand that repeats the shop's storefront (task chat 2026-11-27 22:20 MSK): a visible
strip «Демо-прототип конкурса «ИИкузница»» on every page, and the stand closed for search engines."""
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.agent.loop import Agent
from app.agent.memory import DialogStore
from app.api.main import create_app
from tests.fakes import FakeCatalog, FakeKB, FakeKP, ScriptedLLM

WEB = Path(__file__).resolve().parents[1] / "web"
PHRASE = "Демо-прототип конкурса «ИИкузница»"
META = '<meta name="robots" content="noindex, nofollow">'
PAGES = sorted(p.name for p in WEB.glob("*.html"))


def test_all_pages_listed():
    assert {"index.html", "manager.html", "proof.html", "materials.html"} <= set(PAGES)


@pytest.mark.parametrize("page", PAGES)
def test_page_has_strip_and_noindex(page):
    t = (WEB / page).read_text(encoding="utf-8")
    head, _, body = t.partition("</head>")
    assert META in head, page
    # the strip is the first element of <body>; the phrase is its first, bold phrase, then the honesty sentence
    first = body.split("<body>", 1)[1].lstrip()
    if first.startswith("<!--"):
        first = first.split("-->", 1)[1].lstrip()
    assert first.startswith('<div class="demo-bar" role="note">'), page
    bar = first.split("</div>\n", 1)[0] if page != "index.html" else first[:400]
    assert f"<b>{PHRASE}</b>. Не является сайтом store.softline.ru." in bar, page
    assert "Демо-стенд хакатона" not in t


@pytest.fixture
def client(tmp_path, monkeypatch):
    for k in ("VIDEO_URL", "PRESENTATION_URL", "REPO_URL"):
        monkeypatch.delenv(k, raising=False)
    agent = Agent(llm=ScriptedLLM([], model="qwen/qwen3.8-27b"), catalog=FakeCatalog(), kb=FakeKB(),
                  kp_builder=FakeKP(tmp_path / "kp"), store=DialogStore(tmp_path / "d.sqlite"),
                  log_dir=tmp_path / "logs")
    return TestClient(create_app(agent=agent, web_dir=WEB))


def test_robots_txt_served(client):
    r = client.get("/robots.txt")
    assert r.status_code == 200
    assert "User-agent: *" in r.text and "Disallow: /" in r.text


def test_materials_page_keeps_strip_and_noindex(client):
    t = client.get("/materials").text
    assert f"<b>{PHRASE}</b>" in t and META in t


@pytest.mark.parametrize("path", ["/", "/manager.html", "/proof"])
def test_served_pages_hold_strip(client, path):
    r = client.get(path)
    assert r.status_code == 200 and PHRASE in r.text and META in r.text
