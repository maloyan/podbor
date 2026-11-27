"""Wave 10, batch 2 (A): pasted lists. Paraphrased client texts; product names and offer ids are real feed data."""
from __future__ import annotations

from pathlib import Path

import pytest

from app.agent import spec

DB = Path(__file__).resolve().parent.parent / "var" / "catalog.sqlite"
real = pytest.mark.skipif(not DB.exists(), reason="needs var/catalog.sqlite")

# one line, a tab before each count, rows glued by spaces (the shape of the masked export of the shop chat)
TAB_LIST = ("добрый день! пришлите кп на эти позиции? microsoft windows server 2019 (64-bit)\t6 штук kerio control "
            "\t1 штука windows 10 pro\t53 штуки vsphere 7 enterprise plus\t1 штук veeam backup\t4 штук криптоарм плюс"
            "\t15 штук microsoft office\t54 штук")
NUMBERED = ("1. CryptoPro CSP 5.0 годовая — 10\n2. Astra Linux SE 1.8 Воронеж, РС, 12 мес — 5\n"
            "3. Kaspersky Endpoint Security Стандартный — 30")


@pytest.mark.parametrize("text,qtys", [
    (TAB_LIST, [6, 1, 53, 1, 4, 15, 54]),
    ("Windows 11 Pro - 53 шт, Office 2024 - 54 шт, KES - 20 шт", [53, 54, 20]),
    ("53 x Windows 11 Pro, 8 x Windows 11 Home, 2 x Visio Standard 2024", [53, 8, 2]),
    ("офис 2024 54\nKES 20\nastra linux 5", [54, 20, 5]),
    (NUMBERED, [10, 5, 30]),
])
def test_every_row_is_detected_with_its_own_quantity(text, qtys):
    d = spec.detect(text)
    assert d is not None
    assert [r["quantity"] for r in d["items"]] == qtys  # rows in = rows out


def test_tab_list_names_are_product_names():
    d = spec.detect(TAB_LIST)
    names = [r["name"].lower() for r in d["items"]]
    assert names[0].startswith("microsoft windows server 2019") and "пришлите" not in names[0]
    assert names[1] == "kerio control" and names[-1] == "microsoft office"


def test_a_single_line_with_two_products_is_not_a_list():
    assert spec.detect("нужен KES на 50 шт и KSC на 1 шт") is None


@pytest.mark.parametrize("row,qty,term", [
    ("CryptoPro CSP 5.0 годовая — 10", 10, 12),
    ("Astra Linux SE 1.8 Воронеж, РС, 12 мес — 5", 5, 12),
    ("Microsoft Office 2024", None, None),
    ("КриптоПро CSP 5.0", None, None),
    ("Windows Server 2022 Datacenter 2", 2, None),
    ("office 2024 54", 54, None),
    ("Kaspersky Endpoint Security на 2 года 15 шт", 15, 24),
])
def test_quantity_is_the_rows_own_number(row, qty, term):
    r = spec.parse_row(row)
    assert (r["quantity"], r["term_months"]) == (qty, term)


@pytest.fixture(scope="module")
def cat():
    from app.catalog.store import Catalog
    return Catalog(str(DB))


def _one(cat, text):
    return spec.resolve_row(cat, spec.parse_row(text), 1)


@real
def test_csp_row_keeps_quantity_10(cat):
    r = _one(cat, "CryptoPro CSP 5.0 годовая — 10")
    assert r["status"] in ("exact", "check") and r["quantity"] == 10 and "CSP 5.0" in (r.get("name") or "")


@real
def test_astra_voronezh_workstation_row_is_priced(cat):
    r = _one(cat, "Astra Linux SE 1.8 Воронеж, РС, 12 мес — 5")
    assert r["status"] != "not_found" and r.get("unit_price"), r
    assert "оронеж" in (r.get("name") or ""), r


@real
@pytest.mark.parametrize("text", ["vsphere 7 enterprise plus 1 шт"])
def test_line_with_no_price_is_no_price(cat, text):
    assert _one(cat, text)["status"] == "no_price"


@real
def test_severcart_50_objects_is_the_priced_pack(cat):
    r = _one(cat, "Severcart 50 объектов бессрочная — 1")
    assert r["status"] in ("exact", "check") and r.get("offer_id") == "433333", r


@real
@pytest.mark.parametrize("text", ["microsoft office 54 шт", "криптоарм плюс 15 шт", "windows 11 54 шт"])
def test_organisation_rows_never_get_home_or_private_skus(cat, text):
    r = _one(cat, text)
    name = (r.get("name") or "").lower()
    # «для дома и бизнеса» (Home and Business) allows business use; «для дома», Home, personal do not
    assert not spec.HOME_RE.search(name), r
    assert not any(w in name.replace("для дома и бизнеса", "") for w in ("для дома", "home", "физическ", "персональн")), r


@real
def test_full_tab_list_every_row_out(cat):
    d = spec.detect(TAB_LIST)
    rows = spec.resolve(cat, d["items"])
    assert len(rows) == len(d["items"]) == 7
    assert all(r["status"] in spec.STATUSES for r in rows)


@real
def test_veeam_row_is_absent_with_the_class_hint(cat):
    # the feed holds only StarWind products «for Veeam», no Veeam offer: an honest «нет в каталоге» with the class hint
    r = _one(cat, "veeam backup 4 шт")
    assert r["status"] == "not_found"


# ---------------------------------------------------------------- B. no false «нет цены» / «нет в каталоге»

# (client phrase, quantity, expected state, expected offer id or a word of the line title)
NAMED = [
    ("Severcart, 50 объектов, бессрочная лицензия", 1, "priced", "433333"),
    ("Acronis Cyber Protect Standard для физического сервера", 5, "priced", "кибер бэкап"),
    ("DevExpress DXperience", 1, "no_price", "dxperience"),
    ("Kaspersky Industrial CyberSecurity", 6, "not_in_catalog", None),
    ("CryptoPro CSP 5.0 годовая", 10, "priced", "csp 5.0"),
    ("Astra Linux SE 1.8 Воронеж рабочая станция", 5, "priced", "воронеж"),
    ("САПР Julivi", 1, "priced", "julivi"),
    ("Континент АП", 3, "priced", "континент"),
    ("Autodesk Revit", 1, "no_price", "revit"),
    ("RHEL Server", 1, "no_price", "red hat"),
    ("AnyDesk Solo", 1, "priced", "402265"),
]


@real
@pytest.mark.parametrize("phrase,qty,state,want", NAMED)
def test_named_product_state_scans_the_whole_line(cat, phrase, qty, state, want):
    got = spec.named_offer(cat, phrase, qty)
    # «priced_check»: the line has a priced offer that fits, one slot to confirm: still never «нет цены»
    assert got["state"] == state or (state == "priced" and got["state"] == "priced_check"), got
    if want and want.isdigit():
        assert got["offer_id"] == want, got
    elif want:
        assert want in (got.get("title") or "").lower() + " " + (got.get("name") or "").lower(), got
    if state == "not_in_catalog":
        assert got.get("offer_id") is None  # never an office product for an industrial one


@real
def test_acronis_successor_is_labelled(cat):
    hits = cat.search_lines("Acronis Cyber Protect Standard", limit=3)
    assert hits and hits[0].vendor == "Киберпротект"
    assert "преемник" in (hits[0].note or "")


@real
@pytest.mark.parametrize("msg,model,want", [
    ("Сколько стоит Severcart, профессиональная, 50 объектов, бессрочная?",
     {"text": "Для 50 объектов в каталоге нет цены.", "cards": [], "quick_replies": [], "sources": [],
      "handoff": True, "handoff_code": "no_price"}, "433333"),
    ("Нужен Acronis Cyber Protect Standard для физического сервера, 5 штук",
     {"text": "У вендора Киберпротект такого продукта нет.", "cards": [], "quick_replies": [], "sources": [],
      "handoff": True, "handoff_code": "not_in_catalog"}, None),
])
async def test_false_absence_is_refused_by_code(tmp_path, cat, msg, model, want):
    from app.agent.loop import Agent
    from app.agent.memory import DialogStore
    from app.agent.notify import TelegramNotifier
    from tests.fakes import FakeKB, FakeKP, ScriptedLLM
    agent = Agent(llm=ScriptedLLM([model, model]), catalog=cat, kb=FakeKB(), kp_builder=FakeKP(tmp_path / "kp"),
                  store=DialogStore(tmp_path / "d.sqlite"), log_dir=tmp_path / "logs",
                  notifier=TelegramNotifier(None, None))
    ev = [e async for e in agent.run_turn(None, msg, None)]
    a = next(e.data for e in ev if e.type == "answer")
    assert a["cards"] and a["cards"][0].get("price"), a
    assert not a["handoff"], a
    if want:
        assert a["cards"][0]["offer_id"] == want
    else:
        assert "Кибер Бэкап" in a["cards"][0]["name"]
    assert "нет цены" not in a["text"].lower() and "такого продукта нет" not in a["text"].lower()


@real
@pytest.mark.parametrize("msg", ["Сколько стоит Autodesk Revit?", "Нужен Embarcadero Delphi"])
async def test_named_line_with_no_price_is_answered_by_code(tmp_path, cat, monkeypatch, msg):
    import time

    from app.agent.loop import Agent
    from app.agent.memory import DialogStore
    from app.agent.notify import TelegramNotifier
    from tests.fakes import FakeKB, FakeKP, ScriptedLLM
    monkeypatch.setenv("PREFETCH", "1")
    monkeypatch.setenv("FAST_PATHS", "1")
    llm = ScriptedLLM([])
    agent = Agent(llm=llm, catalog=cat, kb=FakeKB(), kp_builder=FakeKP(tmp_path / "kp"),
                  store=DialogStore(tmp_path / "d.sqlite"), log_dir=tmp_path / "logs",
                  notifier=TelegramNotifier(None, None))
    t0 = time.monotonic()
    ev = [e async for e in agent.run_turn(None, msg, None)]
    a = next(e.data for e in ev if e.type == "answer")
    done = next(e.data for e in ev if e.type == "done")
    assert not llm.seen and a["handoff"] and a["handoff_code"] == "no_price", (a, done.get("path"))
    assert done["path"] == "fast_no_price_line"
    assert time.monotonic() - t0 < 3.0
