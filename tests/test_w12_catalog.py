"""Wave 12: juror round R04b (strict AI technology director, 2026-11-27). Catalog-side fixes.

Client texts are paraphrases; product names, offer ids and prices are real feed data (var/catalog.sqlite)."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from app.catalog import names as N

DB = Path(__file__).resolve().parent.parent / "var" / "catalog.sqlite"
real = pytest.mark.skipif(not DB.exists(), reason="needs var/catalog.sqlite")


# ---------------------------------------------------------------- item 1: edition aliases are scoped per vendor

def test_secret_net_maximal_is_not_smolensk():
    name = "Код безопасности Secret Net Studio 8 (максимальная защита), Электронная лицензия на 1 год"
    ed = N.edition(name, "Код безопасности", "Secret Net Studio 8", {})
    assert ed and "Смоленск" not in ed
    assert "максимальн" in ed.lower()


def test_astra_maximal_is_still_smolensk():
    name = "Astra Linux Special Edition 1.8, уровень защищенности Максимальный, для рабочей станции"
    ed = N.edition(name, "Группа Астра", "Astra Linux Special Edition", {})
    assert ed and "Смоленск" in ed


def test_edition_synonym_scoped():
    assert N.edition_synonym("максимальная", "Группа Астра", "Astra Linux") == "Смоленск"
    assert N.edition_synonym("базовая", "КриптоПро", "КриптоПро для Astra Linux") == "базовая"
    assert N.edition_synonym("максимальная", "Код безопасности", "Secret Net Studio 8") == "максимальная"
    assert N.edition_synonym("усиленная", "Код безопасности", "vGate") == "усиленная"
    # the literal Astra edition word stays what it is everywhere
    assert N.edition_synonym("смоленск", "Панорама КБ", "Панорама") == "Смоленск"


def _lines_with_editions(con, n_lines=15, n_vendors=10):
    rows = con.execute(
        "select line_id, vendor from offers where edition is not null and edition != '' "
        "group by line_id having count(distinct edition) >= 2 order by count(*) desc").fetchall()
    picked, vendors = [], {}
    for lid, vendor in rows:
        if vendors.get(vendor, 0) >= 2:
            continue
        vendors[vendor] = vendors.get(vendor, 0) + 1
        picked.append(lid)
        if len(picked) >= n_lines and len(vendors) >= n_vendors:
            break
    return picked, vendors


@real
def test_every_edition_value_is_written_in_the_offer_itself():
    """Table test over 15+ lines of 10+ vendors: every edition value of an offer (the values a clarifying question
    and its quick replies offer) is a word of that offer's own name or «Версия» param, or an Astra synonym of a word
    of an Astra offer. A value made up by a global alias table (Secret Net Studio «Смоленск») fails."""
    con = sqlite3.connect(DB)
    lines, vendors = _lines_with_editions(con)
    lines.append("kod-bezopasnosti/secret-net-studio-8")
    assert len(set(lines)) >= 15 and len(vendors) >= 10
    bad = []
    for lid in set(lines):
        for name, vendor, params_json in con.execute(
                "select name, vendor, params_json from offers where line_id=?", (lid,)):
            title = con.execute("select title from lines where line_id=?", (lid,)).fetchone()[0]
            params = json.loads(params_json or "{}")
            ed = N.edition(name, vendor, title or "", params)
            hay = (name + " " + " ".join(params.get("Версия", []))).lower().replace("ё", "е")
            for part in (ed or "").split(","):
                p = part.strip().lower().replace("ё", "е")
                if not p:
                    continue
                if p[:5] in hay:
                    continue
                if N.is_astra(vendor, name):
                    continue
                bad.append((lid, name[:80], part))
    assert not bad, bad[:10]


# ---------------------------------------------------------------- item 1: options must be values of the line

def test_drop_foreign_edition_options():
    from app.agent.checker import Seen, drop_foreign_editions

    seen = Seen()
    seen.add_edition("Оптимальная")
    seen.add_edition("Максимальная")
    qrs = ["Оптимальная", "Смоленск", "Максимальная", "1 год", "Позвать оператора"]
    assert drop_foreign_editions(qrs, seen) == ["Оптимальная", "Максимальная", "1 год", "Позвать оператора"]


def test_drop_foreign_edition_options_keeps_all_when_line_has_them():
    from app.agent.checker import Seen, drop_foreign_editions

    seen = Seen()
    for v in ("Смоленск", "Воронеж", "Орел"):
        seen.add_edition(v)
    assert drop_foreign_editions(["Смоленск", "Воронеж", "Орёл"], seen) == ["Смоленск", "Воронеж", "Орёл"]


@real
def test_client_named_edition_filters_the_line():
    from app.agent import tools as T
    from app.agent.checker import Seen
    from app.catalog.store import Catalog
    from tests.fakes import FakeKB
    cat = Catalog(str(DB))
    ctx = T.ToolContext(catalog=cat, kb=FakeKB(), kp_builder=None, store=None, dialog_id="d", seen=Seen(), picks={},
                        client_text="Astra Linux 1.8 Воронеж, 80 АРМ, на 1 год", dialog_slots={})
    assert T.client_edition(ctx, "astralinux/astra-linux-special-edition-1.8") == "Воронеж"
