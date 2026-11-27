"""Wave 14, round R05 item 3: garbage in the text of fallback paths."""
from __future__ import annotations

from app.agent import compose


def test_stray_greeting_inside_the_answer_is_dropped():
    t = "Такого вендора и продукта в каталоге нет. Добрый день. Передал вопрос оператору."
    out = compose.scrub_fragments(t)
    assert "Добрый день" not in out
    assert "Передал вопрос оператору" in out and "в каталоге нет" in out


def test_first_greeting_stays():
    t = "Здравствуйте. Подобрал два варианта."
    assert compose.scrub_fragments(t) == t


def test_numbered_fragment_is_dropped():
    t = "Передал оператору. 1 Помочь с подбором 2 Сделать КП 3 Какую позицию. Он ответит здесь."
    out = compose.scrub_fragments(t)
    assert "Помочь" not in out and "Какую" not in out
    assert "Передал оператору" in out


def test_normal_text_is_unchanged():
    t = "Нашёл Dr.Web на 50 ПК за 80 818,40 ₽. Оформить КП?"
    assert compose.scrub_fragments(t) == t
    t2 = "Цена 5 Лицензий считается так. Вариант 2 дешевле."
    assert compose.scrub_fragments(t2) == t2
