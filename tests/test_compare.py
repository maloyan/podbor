"""Side-by-side comparison of the variants: built by code from catalog facts only (app/agent/render.py)."""
import pytest

from app.agent.render import render_card, render_compare
from tests.fakes import FakeCatalog, FakeKB, FakeKP
from tests.test_agent_wave7 import OWNER_FIRST, dead_chain
from app.agent.loop import Agent
from app.agent.memory import DialogStore
from app.agent.notify import TelegramNotifier

NO_DATA = "нет данных в карточке"


def cards_for(cat, picks, ids):
    return [render_card(cat, oid, picks) for oid in ids]


def picks2():
    return {"1002": {"quantity": 50, "unit_price": "2650", "total": "132500", "covers": 50, "coverage": "band"},
            "2001": {"quantity": 1, "unit_price": "2400", "total": "2400", "covers": 50, "coverage": "exact"}}


def row(block, label):
    return next(r for r in block["rows"] if r["label"].startswith(label))


def test_two_variants_rows_and_marks():
    cat = FakeCatalog()
    picks = picks2()
    cards = cards_for(cat, picks, ["1002", "2001"])
    cards[0]["why"] = "закрывает файлы"
    b = render_compare(cat, cards, picks, cover={"1002": ["файлы"], "2001": ["файлы", "почта"]},
                       missing={"1002": ["почта"], "2001": []}, quantity=50)
    assert len(b["variants"]) == 2
    labels = [r["label"] for r in b["rows"]]
    for want in ("Что закрывает", "Единица лицензии", "Срок", "Тип лицензии", "Количество", "Цена за единицу",
                 "Итого на 50", "Платформа", "Российский вендор", "Поставка", "Чего нет в комплекте",
                 "Почему подходит"):
        assert want in labels, want
    assert row(b, "Итого")["cells"] == ["132 500 ₽", "2 400 ₽"]
    assert row(b, "Чего нет")["cells"] == ["почта", "—"]
    assert row(b, "Срок")["cells"] == ["1 год", "1 год"]
    marks = {m["text"]: m["variant"] for m in b["marks"]}
    assert marks == {"дешевле": 1, "закрывает больше": 1}
    assert "лучш" not in str(b).lower()


def test_missing_data_cells_say_so():
    cat = FakeCatalog()
    picks = picks2()
    cards = cards_for(cat, picks, ["1002", "2001"])
    b = render_compare(cat, cards, picks, cover={}, missing={}, quantity=50)
    assert row(b, "Платформа")["cells"] == [NO_DATA, NO_DATA]  # the fake feed has no platforms
    assert row(b, "Что закрывает")["cells"] == [NO_DATA, NO_DATA]
    assert row(b, "Почему подходит")["cells"] == [NO_DATA, NO_DATA]
    assert row(b, "Российский вендор")["cells"][0].startswith("да")


def test_three_variants():
    cat = FakeCatalog()
    picks = {**picks2(), "5001": {"quantity": 50, "unit_price": "4300", "total": "215000", "covers": 50}}
    cards = cards_for(cat, picks, ["1002", "2001", "5001"])
    b = render_compare(cat, cards, picks, quantity=50)
    assert len(b["variants"]) == 3 and all(len(r["cells"]) == 3 for r in b["rows"])
    assert row(b, "Российский вендор")["cells"][2] == "нет"


def test_bundle_variant_sums_two_items():
    cat = FakeCatalog()
    picks = {**picks2(), "3001": {"quantity": 50, "unit_price": "1250", "total": "62500", "covers": 50}}
    cards = cards_for(cat, picks, ["2001", "1002", "3001"])
    b = render_compare(cat, cards, picks, bundles=[{"ids": ["1002", "3001"], "total": "195000"}], quantity=50)
    assert len(b["variants"]) == 2
    assert b["variants"][1]["offer_ids"] == ["1002", "3001"]
    assert " + " in b["variants"][1]["name"]
    assert row(b, "Итого")["cells"][1] == "195 000 ₽"


def test_one_card_gives_no_block():
    cat = FakeCatalog()
    assert render_compare(cat, cards_for(cat, picks2(), ["1002"]), picks2()) is None


@pytest.fixture
def speed_on(monkeypatch):
    monkeypatch.setenv("PREFETCH", "1")
    monkeypatch.setenv("FAST_PATHS", "1")


async def test_owner_scenario_code_only_has_compare(tmp_path, speed_on):
    agent = Agent(llm=dead_chain(), catalog=FakeCatalog(), kb=FakeKB(), kp_builder=FakeKP(tmp_path / "kp"),
                  store=DialogStore(tmp_path / "d.sqlite"), log_dir=tmp_path / "logs",
                  notifier=TelegramNotifier(None, None))

    async def run(msg, did=None):
        ev = [e async for e in agent.run_turn(did, msg, None)]
        return [e.data for e in ev if e.type == "answer"][0], [e.data for e in ev if e.type == "done"][0]
    a, d = await run(OWNER_FIRST)
    did = d["dialog_id"]
    answers = {"platform": "Exchange", "license_kind": "новая", "term_months": "на год", "quantity": "50"}
    for _ in range(4):
        if a["cards"]:
            break
        asked = agent.store.get(did)["slots"].get("code_asked", {}).get("slot")
        a, d = await run(answers[asked], did)
    assert len(a["cards"]) == 2
    b = a.get("compare")
    assert b and len(b["variants"]) == 2
    totals = row(b, "Итого")["cells"]
    from app.agent.render import _rub
    assert totals == [_rub(c["total"]) for c in a["cards"]]


def test_text_next_to_compare_is_short():
    from app.agent.compose import short_for_compare
    t = ("Для почты и файлов на 50 сотрудников есть два варианта. Первый стоит 135 765 ₽, срок 1 год. "
         "Второй — пакет ровно на 50 за 80 818,40 ₽. Оба от российских вендоров, поставка электронная. Какой выбираете?")
    out = short_for_compare(t)
    assert out.startswith("Для почты") and out.endswith("Какой выбираете?")
    assert "₽" not in out and "поставка" not in out
    assert "не совпадает" in short_for_compare(t + " X не совпадает с запросом: продление.",
                                                protect=["X не совпадает с запросом: продление."])
