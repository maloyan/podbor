"""Rendering of our answers into Webim messages: cards as text, buttons, number fallback, limits."""
from app.agent.policy import OPERATOR_BUTTON
from app.webim.render import BUTTON_ID_RE, card_text, number_choice, render_answer, split_text
from tests.test_webim_fakes import CARD


def test_card_text_has_the_buy_facts():
    t = card_text(CARD)
    for part in ("Kaspersky Endpoint Security", "Артикул: KL4863RAQFS", "1 234 ₽ за единицу", "в наличии",
                 "Кол-во: 50 · итого: 61 700 ₽", "Купить: https://store.softline.ru/kaspersky/kes-std/"):
        assert part in t


def test_card_with_no_price_says_manager():
    t = card_text({"name": "MDaemon", "article": "MD-1", "price": None, "price_text": "цена по запросу",
                   "availability": "цена у менеджера", "url": "https://s/x", "buy_url": None,
                   "note": "на сайте сейчас не купить: цену даст менеджер"})
    assert "цена по запросу" in t and "цену даст менеджер" in t and "Страница: https://s/x" in t
    assert "Купить" not in t


def test_answer_renders_text_cards_sources_kp_and_keyboard(monkeypatch):
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://podbor.example")
    out = {"text": "Вот вариант.", "cards": [CARD], "quick_replies": ["Оформить КП", OPERATOR_BUTTON],
           "sources": [{"title": "Карточка", "url": "https://s/1"}], "kp_url": "/kp/x.pdf", "notice": "ИИ."}
    r = render_answer(out, mode="keyboard")
    full = "\n".join(r.texts)
    assert full.startswith("Вот вариант.")
    assert "Источники:\n1. Карточка: https://s/1" in full
    assert "https://podbor.example/kp/x.pdf" in full
    assert full.rstrip().endswith("ИИ.")
    assert [row[0]["text"] for row in r.keyboard] == ["Оформить КП", OPERATOR_BUTTON]
    assert all(BUTTON_ID_RE.match(row[0]["id"]) for row in r.keyboard)
    assert [t for _, t in r.buttons] == ["Оформить КП", OPERATOR_BUTTON]


def test_numbers_mode_lists_quick_replies_and_maps_back():
    r = render_answer({"text": "Сколько пользователей?", "quick_replies": ["10", "50", OPERATOR_BUTTON]},
                      mode="numbers")
    assert r.keyboard is None
    assert "Ответьте цифрой:\n1. 10\n2. 50\n3. Позвать оператора" in r.texts[-1]
    assert number_choice("3", r.quick) == OPERATOR_BUTTON
    assert number_choice(" 2. ", r.quick) == "50"
    assert number_choice("4", r.quick) is None
    assert number_choice("50 штук", r.quick) is None


def test_button_limits(monkeypatch):
    monkeypatch.setenv("WEBIM_MAX_BUTTONS", "2")
    monkeypatch.setenv("WEBIM_BUTTON_TEXT_CHARS", "10")
    r = render_answer({"text": "x", "quick_replies": ["Очень длинный текст кнопки", "b", "c"]}, mode="keyboard")
    assert len(r.keyboard) == 2
    assert len(r.keyboard[0][0]["text"]) <= 10 and r.keyboard[0][0]["text"].endswith("…")
    assert r.buttons[0][1] == "Очень длинный текст кнопки"  # the click maps to the full text


def test_split_respects_limit_and_keeps_words():
    text = ("слово " * 500).strip() + "\n\n" + "конец"
    parts = split_text(text, limit=300)
    assert len(parts) > 1 and all(len(p) <= 300 for p in parts)
    assert " ".join(parts).split() == text.split()
    assert split_text("короткий", limit=300) == ["короткий"]
