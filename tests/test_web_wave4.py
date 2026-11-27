"""Static checks of the wave 4 web contract: operator button, answer time, stock rule, coupon, sources,
confidence and hand-off reasons, demo prompts, mock data in the real shapes."""
import re
from pathlib import Path

from app.agent import policy, prompts

WEB = Path(__file__).resolve().parent.parent / "web"


def _t(name: str) -> str:
    return (WEB / name).read_text(encoding="utf-8")


def test_operator_button_calls_the_real_endpoint():
    w = _t("widget.js")
    # wave 6: the per-dialog key goes as the header X-Dialog-Key
    assert '"/api/dialogs/" + encodeURIComponent(id) + "/operator", { method: "POST", headers: keyHeaders() }' in w
    assert "pw-opbar" in w and "Позвать оператора" in w
    # the quick reply with the operator label runs the same call, not a chat turn
    assert policy.OPERATOR_BUTTON in w and policy.OPERATOR_BUTTON_EN in w
    assert "if (op) callOperator(); else send(t);" in w
    # with no dialog yet the words go through the chat (the server hands over with no model call)
    assert "if (!dialogId) { send(OP_LABELS[0]); return; }" in w
    # the confirmation is an agent message on the server: the log count moves, the 5 s poll starts
    i = w.index("function callOperator()")
    block = w[i:i + 2600]
    assert "serverCount++" in block and "enterHandoff(" in block
    assert "POLL_MS = 5000" in w


def test_header_subtitle_and_first_step_label():
    w = _t("widget.js")
    assert "Подбор, цены, ключи и документы" in w and "ИИ-ассистент магазина" in w
    i = w.index('if (d && d.tool === "start") {')
    assert "d.label" in w[i:i + 300]


def test_answer_time_chip_from_done():
    w = _t("widget.js")
    assert "doneMs = d && d.ms != null ? +d.ms : null;" in w
    assert '"ответ за " + fmtMs(ms)' in w


def test_card_stock_rule_and_buy_link():
    w = _t("widget.js")
    for needle in ("c.can_buy", "c.buy_url", "c.availability", "Купить на Store", "Открыть на Store", "covers_text"):
        assert needle in w, needle


def test_coupon_fields():
    w = _t("widget.js")
    for needle in ("coupon_code", "coupon_percent", "price_after_coupon", "total_after_coupon", "ans.coupon",
                   "применён"):
        assert needle in w, needle


def test_source_kinds():
    w = _t("widget.js")
    assert "/^card:/" in w and "Карточка товара на Store" in w
    assert "/^kbm:/" in w and '"Ответ менеджера магазина"' in w  # wave 15: «ответ менеджера магазина от ДД.ММ.ГГГГ»


def test_low_confidence_keeps_operator_reply():
    w = _t("widget.js")
    assert 'ans.confidence === "low"' in w and "qr.push(OP_LABELS[0])" in w


def test_manager_reason_labels_cover_all_codes():
    m = _t("manager.js")
    for code in policy.HANDOFF_CODES:
        assert f'["{code}", ' in m, code
    for label in ("нет цены", "нет в каталоге", "особые условия", "тендер", "документы", "клиент позвал оператора",
                  "низкая уверенность", "сбой проверки ответа"):
        assert label in m, label
    assert "handoff_codes" in m and "reason-filter" in m and "confChip" in m
    assert "Сохранить ответ в базу знаний" in m
    h = _t("manager.html")
    assert 'id="reasons"' in h and 'id="reason-filter"' in h


def test_demo_prompts_show_the_owner_points():
    t = _t("index.html")
    got = re.findall(r'<button class="prompt"[^>]*><span>([^<]+)</span>', t)
    assert got == [
        "не знаю, что нужно, но хотим защитить почту и файлы на 50 сотрудников",
        "нужен MDaemon Standard на 25 пользователей на год",
        "оплатили счёт вчера, когда придёт ключ?",
        "можно скидку и отсрочку платежа?",
        "посчитайте: KL4863RAQFS 50 шт., KL4313RAQFS 50 шт., LBW-BC-12M-50-A3 1 шт.",
    ]
    # no manager token on the public page
    assert "demo-manager" not in t and "X-Manager-Token" not in t


def test_mock_uses_real_shapes_and_texts():
    m = _t("mock.js")
    assert prompts.AI_DISCLAIMER in m and prompts.OPERATOR_TEXT in m and prompts.OPERATOR_OFFER in m
    for needle in ("can_buy:", "buy_url:", '"в наличии"', '"цена по запросу · только через менеджера"',
                   "coupon_code:", "price_after_coupon:", "total_after_coupon", "handoff_codes:", "confidence:",
                   "handoff_code:", "kps:", "operator: operator", '"card:', '"kbm:'):
        assert needle in m, needle
    # every mock hand-off code is a real one
    for code in set(re.findall(r'handoff_code: "([a-z_]+)"', m)):
        assert code in policy.HANDOFF_CODES, code


def test_no_html_injection_paths():
    for f in ("widget.js", "manager.js", "mock.js"):
        t = _t(f)
        assert "innerHTML" not in t and "insertAdjacentHTML" not in t and "document.write" not in t, f
