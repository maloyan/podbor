"""Static checks of the wave 8 web contract (simulated jurors: the shop's product manager and a client
researcher): claim and waiting timer on the manager screen, search, KB question, КП link in the card, labels,
settings popover, phone views; widget launcher, reason line, retry, quick-reply guard, mock badge."""
import re
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent / "web"


def _t(name: str) -> str:
    return (WEB / name).read_text(encoding="utf-8")


# ---------------------------------------------------------------- manager screen
def test_claim_and_name_field():
    h, j = _t("manager.html"), _t("manager.js")
    assert 'id="mgr-name"' in h
    assert "localStorage" in j and "podbor.manager_name" in j
    for needle in ('"claim", "Взять в работу"', '"release", "Вернуть в очередь"', '"/" + action', "claimed_by", "e.status === 409"):
        assert needle in j, needle
    # the name goes in the body: a Cyrillic name cannot be an HTTP header value in fetch
    assert "{ name: myName() }" in j


def test_waiting_timer_and_thresholds():
    j = _t("manager.js")
    assert "handoff_at" in j and "WAIT_TARGET_MIN = 2" in j and "WAIT_LATE_MIN = 10" in j
    for cls in ("wait-ok", "wait-warn", "wait-late"):
        assert cls in j, cls
    css = _t("manager.html")
    assert ".wait-warn" in css and ".wait-late" in css


def test_search_box_uses_server_q():
    h, j = _t("manager.html"), _t("manager.js")
    assert 'id="search"' in h
    assert '"/api/manager/dialogs?q=" + encodeURIComponent(' in j


def test_kb_question_prefill_and_minimum():
    j = _t("manager.js")
    assert "kb_question" in j and "KB_Q_MIN = 10" in j
    assert "CONSENT_RE" in j
    assert "под этим вопросом" in j.lower()


def test_kp_line_in_dialog_card():
    j = _t("manager.js")
    assert "kp-top" in j and "Реквизиты заказчика не указаны" in j


def test_labels_low_confidence_steps_slots():
    j = _t("manager.js")
    assert 'LOW_CODES = { model_unavailable: 1, checker_fallback: 1 }' in j
    assert '"шаг агента"' in j
    for tool in ("guard", "checker", "product_page", "price_offer", "need_variants", "fast_exact", "operator"):
        assert re.search(r"\b" + tool + r":", j), tool
    # slots: only known keys, never a raw key such as page_info
    assert "if (!SLOT_RU[k2]) return false;" in j
    assert '"Клиенту нужно сейчас"' in j


def test_system_section_holds_notify_test():
    # wave 11: the settings popover became the section «Система»
    h = _t("manager.html")
    i = h.index('id="system"')
    assert 'id="notify-test"' in h[i:i + 1600] and 'id="proof-link"' in h[i:i + 1600]


def test_phone_views():
    h = _t("manager.html")
    assert "body.has-detail .stats" in h or ".has-detail-page .stats" in h


# ---------------------------------------------------------------- widget
def test_launcher_and_header_name_after_purchase_use():
    w, idx = _t("widget.js"), _t("index.html")
    assert "Подобрать ПО" not in w
    assert '"Помощник Store"' in w
    assert "Подбор, цены, ключи и документы" in w
    assert 'data-title", "Помощник Store"' in idx
    assert "После покупки" in w  # one after-purchase example on the first screen


def test_reason_line_under_card():
    w = _t("widget.js")
    assert "Почему подходит: " in w and "c.why" in w and "pw-card-why" in w
    assert ".pw-card-why" in _t("widget.css")


def test_retry_after_degraded_answer():
    w = _t("widget.js")
    assert "Повторить вопрос" in w
    assert "doneEv.degraded" in w and '"model_unavailable"' in w
    assert "retried[" in w and "managerSeen" in w


def test_quick_replies_need_a_question():
    w = _t("widget.js")
    assert "function asksQuestion(" in w
    assert "if (!asksQuestion(ans.text)) qr = qr.filter(function (t) { return isOpLabel(t) || isNextStep(t); });" in w
    assert "NEXT_STEP_RE" in w


def test_mock_badge_and_no_mock_links():
    w, j = _t("widget.js"), _t("manager.js")
    assert "ДЕМО-РЕЖИМ БЕЗ СЕРВЕРА" in w and "ДЕМО-РЕЖИМ БЕЗ СЕРВЕРА" in j
    for name in ("index.html", "manager.html"):
        assert not re.search(r'href="[^"]*mock=1', _t(name)), name
