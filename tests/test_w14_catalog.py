"""Wave 14, round R05: catalog fixes (needs, unit phrases, absent edition). Real feed data (var/catalog.sqlite)."""
from __future__ import annotations

from pathlib import Path

import pytest

DB = Path(__file__).resolve().parent.parent / "var" / "catalog.sqlite"
real = pytest.mark.skipif(not DB.exists(), reason="needs var/catalog.sqlite")


@pytest.fixture(scope="module")
def cat():
    from app.catalog.store import Catalog

    return Catalog(str(DB))


@real
def test_unit_phrase_names_the_offer_in_another_case_form(cat):
    """Batch 2 F: «физический сервер» is the offer's «для физического сервера» (Кибер Бэкап, 7 priced offers)."""
    res = cat.pick_offer("cyberprotect/кибер-бэкап-стандартная-редакция", quantity=1, edition="физический сервер")
    assert res.status == "exact"
    assert "физического сервера" in res.offer.name


@real
def test_counted_connections_are_no_remote_access_need(cat):
    ids = [h.need_id for h in cat.need_categories("интернет контроль сервер стоимость на 35 подключений")]
    assert "remote_access" not in ids and not any("удал" in h.title.lower() for h in
                                                  cat.need_categories("стоимость на 35 подключений"))


@real
def test_counted_workplaces_are_no_antivirus_need(cat):
    ids = [h.need_id for h in cat.need_categories("у нас 3D-студия, 6 рабочих мест, бюджет 400 тысяч")]
    assert "endpoint_av" not in ids


@real
def test_antivirus_need_still_matches_with_a_word_of_the_need(cat):
    ids = [h.need_id for h in cat.need_categories("защитить почту и файлы на 50 сотрудников")]
    assert ids[0] == "endpoint_av" and "mail_security" in ids


@real
def test_absent_edition_never_names_an_unrelated_line(cat):
    """OriginPro: «Ближайшее: фотобарабан Sindoh» came from a closest line that shares no word with the query."""
    for h in cat.search_lines("Pro лицензия hot seat на год", limit=6):
        if h.edition_absent:
            assert h.closest and any(w in h.closest.lower() for w in ("pro",)), (h.title, h.closest)
