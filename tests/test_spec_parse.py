"""Specification check, part 1: detection and row parsing by code (app/agent/spec.py). Pure functions, no catalog.
The client texts are made up; real requests are referred to by record id only."""
from app.agent import spec


def test_two_lines_with_articles_are_a_list():
    s = spec.detect("KL4863RAQFS - 50 шт\nLBW-BC-12M-25-A3 1 шт")
    assert s is not None and len(s["items"]) == 2
    a, b = s["items"]
    assert a["article"] == "KL4863RAQFS" and a["quantity"] == 50
    assert b["article"] == "LBW-BC-12M-25-A3" and b["quantity"] == 1


def test_one_line_is_not_a_list():
    assert spec.detect("нужен Kaspersky Endpoint Security на 50 пользователей") is None
    assert spec.detect("не знаю, что нужно, но хотим защитить почту и файлы на 50 сотрудников") is None


def test_two_plain_lines_without_quantity_or_article_are_not_a_list():
    assert spec.detect("Здравствуйте!\nПодскажите, есть ли у вас антивирус для офиса?") is None
    assert spec.detect("Нужен касперский на 50 ПК\nи можно ли на 2 года?") is None


def test_semicolon_list_on_one_line():
    s = spec.detect("Kaspersky Endpoint Security для бизнеса Стандартный — 30 шт; Windows 11 Pro x3")
    assert s is not None and [i["quantity"] for i in s["items"]] == [30, 3]
    assert s["items"][0]["name"].startswith("Kaspersky Endpoint Security")
    assert s["items"][1]["name"] == "Windows 11 Pro"


def test_quantity_forms():
    p = spec.parse_row
    assert p("1. Dr.Web Desktop Security Suite на 25 пользователей")["quantity"] == 25
    assert p("1. Dr.Web Desktop Security Suite на 25 пользователей")["unit_word"].startswith("пользовател")
    assert p("- Windows 11 Pro x10")["quantity"] == 10
    assert p("AnyDesk Standard на 1 год — 5 рабочих мест")["quantity"] == 5
    assert p("AnyDesk Standard на 1 год — 5 рабочих мест")["term_months"] == 12
    assert p("Касперский стандартный, 2 лицензии")["quantity"] == 2
    assert p("Microsoft Office 2021")["quantity"] is None  # a version year is not a quantity
    assert p("Server 2022 Standard - 4")["quantity"] == 4


def test_term_and_kind_words():
    r = spec.parse_row("Kaspersky Endpoint Security продление на 2 года 50 шт")
    assert r["term_months"] == 24 and r["license_kind"] == "renewal" and r["quantity"] == 50
    assert spec.parse_row("Кибер Бэкап бессрочная 3 шт")["term_months"] == 0


def test_tab_paste_from_excel():
    text = "Артикул\tНаименование\tКол-во\nKL4863RAQFS\tKES Стандартный\t50\nFQC-10572\tWindows 11 Pro\t3\n"
    s = spec.detect(text)
    assert s is not None and len(s["items"]) == 2
    assert s["items"][0]["article"] == "KL4863RAQFS" and s["items"][0]["quantity"] == 50
    assert s["items"][1]["article"] == "FQC-10572" and s["items"][1]["quantity"] == 3
    assert s["items"][1]["name"] == "Windows 11 Pro"


def test_free_text_around_the_list_is_kept():
    text = ("Добрый день, нужно КП на:\nKL4863RAQFS 50 шт\nFQC-10572 3 шт\nСпасибо!")
    s = spec.detect(text)
    assert s is not None and len(s["items"]) == 2
    assert "нужно КП" in s["free"] and "Спасибо" in s["free"]


def test_id_store_article():
    r = spec.parse_row("ID Store 402266 — 2 шт")
    assert r["article"] == "ID Store 402266" and r["quantity"] == 2


def test_rows_above_40_overflow():
    text = "\n".join(f"KL4863RAQFS-{i:02d} {i} шт" for i in range(1, 46))
    s = spec.detect(text)
    assert len(s["items"]) == 40 and len(s["overflow"]) == 5


def test_client_text_is_masked_and_short():
    r = spec.parse_row("Kaspersky Endpoint Security для бизнеса Стандартный базовая лицензия на 1 год 50 шт ivan@mail.ru")
    assert len(r["raw"]) <= 60 and "@" not in r["raw"]


def test_kp_and_clarify_intents():
    assert spec.kp_intent("Сделать КП на точные позиции")
    assert spec.kp_intent("да, КП") and spec.kp_intent("оформляйте")
    assert not spec.kp_intent("а есть российский аналог?")
    assert spec.clarify_intent("Уточнить позиции «проверьте»")


def test_edit_commands():
    rows = [{"n": 1, "name": "Kaspersky Endpoint Security", "article": "KL4863RAQFS", "in": {"name": "Kaspersky"}},
            {"n": 2, "name": "Dr.Web Комплексная защита", "article": "LBW-BC-12M-25-A3", "in": {"name": "Dr.Web"}},
            {"n": 3, "name": "Windows 11 Pro", "article": "FQC-10572", "in": {"name": "Windows 11 Pro"}}]
    assert spec.edit_command("уберите третью позицию", rows) == ("remove", {"n": 3})
    assert spec.edit_command("удалите позицию 2", rows) == ("remove", {"n": 2})
    assert spec.edit_command("в позиции 1 поставьте 60 шт", rows) == ("quantity", {"n": 1, "quantity": 60})
    assert spec.edit_command("добавьте ещё 5 лицензий Dr.Web", rows) == ("add_qty", {"n": 2, "delta": 5})
    op, args = spec.edit_command("добавьте FQC-10572 2 шт", rows)
    assert op == "add_qty" and args == {"n": 3, "delta": 2}
    op, args = spec.edit_command("добавьте ещё Кибер Бэкап 3 шт", rows)
    assert op == "add" and args["row"]["quantity"] == 3
    assert spec.edit_command("а есть российский аналог?", rows) is None
