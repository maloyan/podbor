"""Static checks of module C (web/): files exist, no external CDN, no innerHTML, no smooth scroll."""
import re
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent / "web"
FILES = ["index.html", "manager.html", "widget.js", "widget.css", "manager.js", "mock.js"]


def _text(name: str) -> str:
    return (WEB / name).read_text(encoding="utf-8")


def test_files_exist():
    for f in FILES:
        assert (WEB / f).is_file(), f


def test_no_external_scripts_or_styles():
    for f in ("index.html", "manager.html"):
        t = _text(f)
        assert not re.search(r"<script[^>]+src=[\"']https?://", t), f
        assert not re.search(r"<link[^>]+href=[\"']https?://", t), f
        assert "fonts.googleapis" not in t


def test_no_inner_html_and_no_smooth_scroll():
    for f in FILES:
        t = _text(f)
        assert "innerHTML" not in t, f
        assert "scroll-behavior" not in t, f
        assert "behavior: \"smooth\"" not in t and "behavior:'smooth'" not in t, f


def test_widget_contract():
    w = _text("widget.js")
    for needle in ("/api/chat", "/api/dialogs/", "sessionStorage", "page_url", "Повторить",
                   "Новый диалог", "Шаги агента", "Открыть на Store", "Черновик КП (PDF)",
                   "Передал диалог менеджеру. Он увидит всю переписку и подбор."):
        assert needle in w, needle


def test_manager_contract():
    m = _text("manager.js")
    for needle in ("X-Manager-Token", "/api/manager/queue", "/api/manager/dialogs", "/api/manager/unanswered",
                   "/api/manager/stats", "/reply", "/approve", "POLL_MS = 5000"):
        assert needle in m, needle
