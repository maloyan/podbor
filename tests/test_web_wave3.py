"""Static checks of the wave 3 web contract: new API fields are used, demo prompts, mock data, mock КП."""
import re
from pathlib import Path

from pypdf import PdfReader

WEB = Path(__file__).resolve().parent.parent / "web"


def _t(name: str) -> str:
    return (WEB / name).read_text(encoding="utf-8")


def test_widget_keeps_dialog_id_from_first_step():
    w = _t("widget.js")
    i = w.index('if (ev === "step") {')
    block = w[i:i + 400]
    assert "d.dialog_id" in block and 'store("set", KEY' in block
    # the id is stored before the start step is skipped
    assert block.index("d.dialog_id") < block.index('d.tool === "start"')


def test_widget_card_fields():
    w = _t("widget.js")
    for needle in ("c.covers", "пакет на ", "покрывает ", "c.buyer_note", "только для юрлиц", "pw-card-calc", " = "):
        assert needle in w, needle


def test_widget_manager_source_and_polling():
    w = _t("widget.js")
    assert "kbm:" in w and "ответ менеджера" in w
    assert "POLL_MS = 5000" in w
    assert '"/api/dialogs/"' in w
    assert '"handoff"' in w and '"pending"' in w
    assert "pw-open" in w and "stopPoll" in w  # polls only while the panel is open
    assert '"Менеджер"' in w


def test_manager_learning_loop_and_stats():
    m = _t("manager.js")
    for needle in ("save_to_kb", "question", "author", "/api/manager/kb", "Сохранить ответ в базу знаний",
                   "Вопрос клиента (как его задают)", "closed_without_manager_share", "tokens_cached",
                   "outcomes", "handoff_summary", "Открытый вопрос клиента", "Предложено"):
        assert needle in m, needle
    h = _t("manager.html")
    for needle in ("База знаний: ответы менеджеров", 'data-tab="kb"', "o-offer", "o-kb", "o-clarify",
                   "o-handoff", "o-refuse", "s-cache"):
        assert needle in h, needle


def test_demo_prompts_and_footer():
    t = _t("index.html")
    prompts = re.findall(r'<button class="prompt"[^>]*><span>([^<]+)</span>', t)
    assert prompts[:3] == [
        "не знаю, что нужно, но хотим защитить почту и файлы на 50 сотрудников",
        "нужен MDaemon Standard на 25 пользователей на год",
        "есть ли российский аналог Microsoft Office?",
    ]
    assert len(prompts) == 4
    assert re.findall(r"\b(?:KL\d{4}RAQFS|LBW-BC-12M-50-A3)\b", prompts[3]) == ["KL4863RAQFS", "KL4313RAQFS", "LBW-BC-12M-50-A3"]
    assert 'id="repo-link"' in t and "{{REPO_URL}}" in t
    assert 'id="eval-line"' in t and "{{EVAL_LINE}}" in t
    assert "hidden = true" in t


def test_mock_matches_new_shapes():
    m = _t("mock.js")
    for needle in ("covers:", "buyer_note:", "closed_without_manager_share", "outcomes:", "tokens_cached",
                   "kb_added", '"/kb"', "kb_id", "handoff_summary:", "kbm:", 'tool: "start"', "dialog_id: h.id"):
        assert needle in m, needle
    assert "mock-kp-mdaemon.pdf" in m and (WEB / "mock-kp-mdaemon.pdf").is_file()


def test_mock_kp_comes_from_kp_py():
    for f in ("mock-kp.pdf", "mock-kp-mdaemon.pdf"):
        t = " ".join(p.extract_text() for p in PdfReader(str(WEB / f)).pages)
        t = re.sub(r"\s+", " ", t)
        assert "ПАО «Софтлайн» предлагает" in t, f
        assert "Цены из каталога Store на 25.11.2026. НДС уточнит менеджер." in t, f
        assert "ЧЕРНОВИК" in t
    assert "1 шт. (пакет на 30 пользователей)" in re.sub(
        r"\s+", " ", PdfReader(str(WEB / "mock-kp-mdaemon.pdf")).pages[0].extract_text())
