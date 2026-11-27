"""Wave 21: the owner's check scenario in other wordings and the juror replay items.
Client phrases are paraphrases, not real client chats."""
from __future__ import annotations

from pathlib import Path

import pytest

DB = Path(__file__).resolve().parent.parent / "var" / "catalog.sqlite"
real = pytest.mark.skipif(not DB.exists(), reason="needs var/catalog.sqlite")


@pytest.mark.parametrize("text", [
    "почта в облаке, Яндекс 360, у всех Windows, лицензия на год, раньше ничего не покупали",
    "Нет, Яндекс 360 у нас уже есть, почта там. Нужна защита от вирусов для 50 компьютеров",
    "у нас Google Workspace, компьютеры на Windows",
    "почта на Microsoft 365, нужна защита рабочих мест",
    "пользуемся Mail.ru для бизнеса",
])
def test_infra_named_is_what_the_client_has(text):
    from app.agent.loop import infra_named

    assert infra_named(text)


def test_need_slot_turn_needs_an_earlier_need():
    """Regression of wave 21 (j12-101640, r-102824): the need a search of this turn finds is not a need dialog, so the
    named product's state by code still runs after the deadline."""
    from app.agent.loop import need_slot_turn

    assert not need_slot_turn({}, None)  # first turn: the need is only in this turn's slot updates
    assert need_slot_turn({"need_categories": [650]}, None)  # slot answer of a need dialog
    assert not need_slot_turn({"need_categories": [650]}, "Kaspersky")  # a named vendor is a product ask


@real
@pytest.mark.parametrize("text,need", [
    ("чтобы сотрудники подключались к своим рабочим компьютерам из дома, 15 человек", "remote_access"),
    ("нужен удалённый доступ к рабочим ПК для 10 сотрудников", "remote_access"),
    ("ворд и эксель на один ноутбук", "office"),
    ("защитить ноутбуки сотрудников, которые работают из дома, 20 штук", "endpoint_av"),
    ("Нет, антивирус не нужен. Нужен именно удалённый доступ к рабочим ПК для 15 человек", "remote_access"),
    ("Посоветуйте антивирус на домашний комп и телефон жены, подешевле", "home_av"),
])
def test_plain_word_needs(text, need):
    from app.catalog.needs import match_needs
    from app.catalog.store import Catalog

    hits = match_needs(text, Catalog(str(DB)))
    assert hits and need in hits[0].need_id


@pytest.fixture(scope="module")
def kb(tmp_path_factory):
    from app.kb.kb import KnowledgeBase

    return KnowledgeBase(db_path=tmp_path_factory.mktemp("kb21") / "kb.sqlite")


@pytest.mark.parametrize("q,a", [
    ("Документы через ЭДО отправляете?", "Нет, через ЭДО документы не отправляем, только бумажные оригиналы почтой."),
    ("Мы из Казахстана, получится заплатить на сайте нашей казахстанской картой?",
     "Да, можно: онлайн-оплата в личном кабинете принимает карты Visa и Mastercard любых иностранных банков."),
])
def test_manager_entry_on_an_official_topic_is_flagged(kb, q, a):
    from app.kb.conflict import find_conflict, flag_label

    c = find_conflict(kb, q, a)
    assert c is not None and c["kind"] == "covered"
    assert flag_label(c).startswith("тема есть в справке магазина: ")


@pytest.mark.parametrize("q,a", [
    ("Можно ли перевыставить счёт на другое юрлицо нашей группы компаний?",
     "Да, можно: пришлите новые реквизиты в этот чат, перевыставим в течение одного рабочего дня."),
    ("Можно ли перевыставить счёт на другое юрлицо?", "Да, пришлите реквизиты новой компании, перевыставим."),
])
def test_demo_entry_is_not_covered(kb, q, a):
    from app.kb.conflict import find_conflict

    assert find_conflict(kb, q, a) is None


def test_os_mismatch():
    from app.agent.loop import client_os, os_mismatch

    win = {"name": "Microsoft Office для дома 2024, Электронная лицензия на 1 ПК, бессрочная", "platforms": ["Windows"]}
    mac = {"name": "Microsoft Office для дома 2024 для Mac", "platforms": ["macOS"]}
    want = client_os("Есть Microsoft Office для Mac навсегда, без подписки, для дома?")
    assert want == ["macOS"]
    assert os_mismatch(want, win) and not os_mismatch(want, mac)
    assert not os_mismatch(client_os("Office на ноутбук"), win)
    assert client_os("свой почтовый сервер на Linux, рабочие места на Windows") == []
    assert not os_mismatch(want, {"name": "Офисный пакет", "platforms": []})


def test_key_problem_with_vendor_word():
    from app.agent import aftersale

    assert aftersale.topic("Оплатил вчера, а ключ Касперского так и не пришёл на почту. Что делать?") == "key"
    assert aftersale.problem_said("ключ Dr.Web не пришёл, хотя оплатил")


@pytest.mark.parametrize("text", [
    "Нужен Яндекс 360 для бизнеса на 20 человек",
    "сколько стоит Microsoft 365 на год?",
    "хотим перевести почту в Яндекс 360, сколько стоит",
    "нужен Kaspersky на 50 ПК",
])
def test_infra_named_not_a_purchase(text):
    from app.agent.loop import infra_named

    assert not infra_named(text)
