"""Brand layer of web/: Softline tokens, self-hosted Montserrat, the official logo, the honesty line."""
import re
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent / "web"


def _t(name: str) -> str:
    return (WEB / name).read_text(encoding="utf-8")


def test_brand_tokens_and_colors():
    css = _t("brand.css")
    for token in ("--sl-crimson: #A50F2D", "--sl-gray: #A6A8AB", "--sl-blue: #2396D3", "--sl-graphite: #686968",
                  "--sl-black: #212424", "--sl-bg: #F0F2F6", "--sl-font:"):
        assert token in css, token
    for page in ("index.html", "manager.html"):
        assert "brand.css?v=" in _t(page), page
    # the widget reads the same tokens, with the same values as fallbacks
    w = _t("widget.css")
    assert "var(--sl-crimson, #A50F2D)" in w and "var(--sl-font," in w


def test_fonts_are_self_hosted_with_licence():
    for css in ("brand.css", "widget.css"):
        t = _t(css)
        urls = re.findall(r"url\(\"?([^\")]+)\"?\)", t)
        assert urls, css
        assert all(u.startswith("fonts/montserrat-") and u.endswith(".woff2") for u in urls), css
        assert "font-display: swap" in t
        for u in urls:
            assert (WEB / u).is_file(), u
        assert "googleapis" not in t and "gstatic" not in t and "http" not in t.split("*/", 1)[1]
    for w in (400, 500, 600, 700):
        for s in ("latin", "latin-ext", "cyrillic"):
            assert (WEB / "fonts" / f"montserrat-{s}-{w}-normal.woff2").is_file()
    assert "SIL Open Font License" in (WEB / "fonts" / "OFL.txt").read_text(encoding="utf-8")


def test_logo_and_honesty_line():
    assert (WEB / "img" / "softline-logo-400.png").is_file()
    for page in ("index.html", "manager.html"):
        t = _t(page)
        assert 'src="img/softline-logo-400.png"' in t and 'alt="Софтлайн Решения"' in t, page
    idx = _t("index.html")
    assert "<b>Демо-прототип конкурса «ИИкузница»</b>" in idx  # organizer's condition, task chat 2026-11-27 22:20
    assert "Не является сайтом store.softline.ru." in idx
    # wave 11: the feed date and the offer count come from /healthz, not from static text
    assert '<span id="feed-line">Каталог: фид Store</span>' in idx and '" от " + ru(c.feed_date)' in idx


def test_no_dark_mode_override_of_brand():
    # the brand book prefers a white background; one light theme keeps contrast checked
    for f in ("index.html", "manager.html", "widget.css", "brand.css"):
        assert "prefers-color-scheme" not in _t(f), f
