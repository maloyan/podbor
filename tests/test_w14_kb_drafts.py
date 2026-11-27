"""Wave 14, batch 2 E: manager answers with facts of one dialog are drafts; the stand owner's tool."""
from __future__ import annotations

import pytest

from app.agent import compose
from app.agent.memory import DialogStore, kb_needs_review
from app.api import kb_admin


@pytest.mark.parametrize("answer", [
    "Ответим вам до 18:00, пришлём счёт.",
    "Лицензия стоит 4 500 ₽ за год.",
    "Вам перезвонит Иван Петрович Сидоров.",
    "Напишите на help@example.com или позвоните +7 495 123-45-67.",
    "Пришлём завтра.",
    "Менеджер Анна свяжется с вами.",
])
def test_facts_of_one_dialog_make_a_draft(answer):
    assert kb_needs_review(answer)


@pytest.mark.parametrize("answer", [
    "Ключ приходит на почту после оплаты. Если письма нет, проверьте папку спам.",
    "Закрывающие документы находятся в личном кабинете, раздел «Счета и платежи».",
])
def test_general_answers_stay_in_the_search(answer):
    assert not kb_needs_review(answer)


@pytest.fixture
def store(tmp_path, monkeypatch):
    # wave 15: the draft state is off by default; the shop that wants a second look sets KB_MANAGER_REVIEW=1
    monkeypatch.setenv("KB_MANAGER_REVIEW", "1")
    return DialogStore(tmp_path / "d.sqlite")


def test_draft_is_not_replayed_until_approved(store):
    plain = store.kb_add("как получить ключ после оплаты", "Ключ приходит на почту после оплаты.", "Анна")
    draft = store.kb_add("как быстро пришлёте счёт на оплату", "Пришлём счёт сегодня до 18:00.", "Анна")
    assert [e["id"] for e in store.kb_added_search("как быстро пришлёте счёт на оплату")] == []
    assert store.kb_added_search("как получить ключ после оплаты")[0]["id"] == plain
    rows = {e["id"]: e for e in store.kb_added()}
    assert rows[draft]["draft"] is True and rows[plain]["draft"] is False
    assert store.kb_approve(draft) is True
    assert store.kb_added_search("как быстро пришлёте счёт на оплату")[0]["id"] == draft


def test_cli_list_delete_approve(store, tmp_path, capsys):
    db = str(tmp_path / "d.sqlite")
    a = store.kb_add("вопрос про время ответа", "Ответим до 18:00.", "Анна")
    assert kb_admin.main(["--db", db, "--list"]) == 0
    out = capsys.readouterr().out
    assert f"kbm:{a}" in out and "ЧЕРНОВИК" in out
    assert kb_admin.main(["--db", db, "--approve", str(a)]) == 0
    assert "в поиске" in (kb_admin.main(["--db", db, "--list"]) or capsys.readouterr().out)
    assert kb_admin.main(["--db", db, "--delete", str(a)]) == 0
    assert kb_admin.main(["--db", db, "--delete", str(a)]) == 1  # no such entry now


def test_copilot_draft_time_must_come_from_the_dialog():
    draft = "Здравствуйте. Ответим до 18:00. Ключ придёт на почту."
    out = compose.drop_unsourced_times(draft, "клиент пишет ключ не пришёл")
    assert "18:00" not in out and "Ключ придёт" in out
    kept = compose.drop_unsourced_times(draft, "клиент: нужно до 18:00")
    assert "18:00" in kept
