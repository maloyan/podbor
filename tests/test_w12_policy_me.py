"""Wave 12, item 5: price pressure with no percent is a discount ask (the 5 % coupon and the operator offer)."""
import pytest

from app.agent.policy import discount_ask


@pytest.mark.parametrize("t", ["дорого", "дайте скидку", "у конкурента дешевле на 38 %", "сделайте дешевле",
                               "сделайте 70 000, иначе ухожу", "дороговато для нас", "too expensive", "снизьте цену"])
def test_price_pressure_is_a_discount_ask(t):
    assert discount_ask(t) and discount_ask(t)["discount"]


@pytest.mark.parametrize("t", ["Дорогой менеджер, нужен KES на 10 ПК", "сделайте КП", "нужен Kaspersky на 25 ПК"])
def test_not_pressure(t):
    assert not discount_ask(t)


def test_architecture_tokens_are_not_articles():
    from app.agent.loop import article_codes
    assert article_codes("x86-64") == []
    assert article_codes("нужна для ARMv8 и amd64, 64-bit") == []
    assert article_codes("KL4863RAMFS и LBW-BC-12M-50-A3") == ["KL4863RAMFS", "LBW-BC-12M-50-A3"]


def test_arch_question_drops_edition_buttons():
    from app.agent.checker import drop_off_slot_options
    t = "Уточните архитектуру сервера: x86-64 или ARMv8?"
    assert drop_off_slot_options(t, ["Воронеж", "Орел", "Смоленск", "x86-64"]) == ["x86-64"]
    assert drop_off_slot_options("Какая редакция нужна?", ["Воронеж", "Орел"]) == ["Воронеж", "Орел"]


def test_need_gate_passes_when_infrastructure_is_known():
    from tests.test_agent_wave8 import W8Catalog, ctx_for
    from app.agent import tools as T
    assert T.infra_known(ctx_for(W8Catalog(), "почта на своём Exchange, 50 сотрудников, файлы на Windows Server"))
    assert not T.infra_known(ctx_for(W8Catalog(), "хотим защитить почту и файлы на 50 сотрудников"))


async def test_need_gate_refusal_names_the_question():
    from tests.test_agent_wave8 import W8Catalog, ctx_for
    from app.agent import tools as T
    import json
    ctx = ctx_for(W8Catalog(), "хотим защитить почту и файлы на 50 сотрудников")
    r = await T.run_tool("need_variants", {"category_ids": [1]}, ctx)
    assert T.NEED_GATE_QUESTION in json.loads(r.content)["error"] and ctx.need_gate_refusals == 1


def test_kb_answer_drops_past_order_question():
    from app.agent.compose import close_kb
    out = close_kb("Ключ в кабинете lk.softline.ru. Подскажите, какой продукт был в заказе?")
    assert not out.rstrip().endswith("?") and "Позвать оператора" in out
