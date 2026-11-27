"""«История диалогов» in the widget: the button and the panel exist, the list lives in localStorage only, and the
ids, classes and labels that the demo script (pitch/drive_demo.py) drives stay as they were."""
import re
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent / "web"


def _t(name: str) -> str:
    return (WEB / name).read_text(encoding="utf-8")


def test_history_button_and_panel():
    w = _t("widget.js")
    assert 'histBtn.title = "История диалогов"' in w
    assert 'histBtn.setAttribute("aria-label", "История диалогов")' in w
    for needle in ("pw-hist", "pw-hist-row", "← Назад", "Пока один диалог", "Очистить историю", "HIST_MAX = 20"):
        assert needle in w, needle
    # a row opens the dialog with the same restore() as a page reload
    body = w[w.index("function histOpen("):w.index("function histClearAll(")]
    assert "restore()" in body and "store(\"set\", KEY, dialogId)" in body
    css = _t("widget.css")
    assert ".pw-root.pw-histopen .pw-hist { display: flex; }" in css
    assert ".pw-root.pw-histopen .pw-log, .pw-root.pw-histopen .pw-composer { display: none; }" in css


def test_history_is_browser_only():
    w = _t("widget.js")
    assert 'HIST_KEY = KEY + ".history"' in w and "window.localStorage" in w
    hist = w[w.index("// ---------- «История диалогов»"):w.index("function histClearAll(")]
    assert "fetch(" not in hist  # no new server call for the list or its marks
    # the current dialog still lives in sessionStorage of the tab (the demo script reads it there)
    assert "window.sessionStorage.getItem(k)" in w and 'var KEY = MOCK ? "podbor.mock.dialog_id" : "podbor.dialog_id";' in w


def test_demo_script_selectors_unchanged():
    w = _t("widget.js")
    assert 'newBtn.type = "button"; newBtn.title = "Новый диалог"; newBtn.setAttribute("aria-label", "Новый диалог");' in w
    assert w.count('setAttribute("aria-label", "Новый диалог")') == 1  # no second button with the label the demo clicks
    for cls in ('"pw-launcher"', '"pw-panel"', '"pw-log"', '"pw-input"', '"pw-msg pw-msg-agent"', '"pw-steps-live"',
                '"pw-empty"', '"pw-ho"', '"pw-file"', '"pw-msg pw-msg-manager"'):
        assert cls in w, cls
    # the new button sits before «Новый диалог» in the header, the log and the input stay in the panel
    assert "head.appendChild(histBtn); head.appendChild(newBtn);" in w
    assert "panel.appendChild(log); panel.appendChild(composer);" in w


def test_version_tag_bumped_on_both_pages():
    tags = {re.search(r'WEB_VERSION = "([^"]+)"', _t(f)).group(1) for f in ("index.html", "manager.html")}
    assert tags == {"w18-20261128a"}  # 2026-11-28: demo strip «Демо-прототип конкурса «ИИкузница»», noindex
