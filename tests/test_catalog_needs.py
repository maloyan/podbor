from app.catalog.needs import load_needs
from tests.fixtures.catalog_fixtures import cat, full_cat, small_db  # noqa: F401

import pytest


def test_needs_yaml_shape():
    needs = load_needs()
    assert 38 <= len(needs) <= 50
    for n in needs:
        assert n["title"] and n["words"] and n["category_ids"]
        assert 2 <= len(n["questions"]) <= 3


def test_customer_example_on_fixture(cat):
    hits = cat.need_categories("хотим защитить почту и файлы на 50 сотрудников")
    ids = [h.need_id for h in hits]
    assert "mail_security" in ids and "endpoint_av" in ids
    assert ids.index("endpoint_av") < 3 and ids.index("mail_security") < 3
    mail = next(h for h in hits if h.need_id == "mail_security")
    assert 650 in mail.category_ids and mail.questions


@pytest.mark.slow
def test_every_need_category_exists_and_has_offers(full_cat):
    info = {c.id: c for c in full_cat.categories()}
    bad = [(n["id"], c) for n in load_needs() for c in n["category_ids"] if c not in info or info[c].n_offers == 0]
    assert not bad, bad


@pytest.mark.slow
def test_customer_example_priced_categories(full_cat):
    hits = full_cat.need_categories("хотим защитить почту и файлы на 50 сотрудников")
    for h in hits[:2]:
        info = {c.id: c for c in full_cat.categories()}
        assert info[h.category_ids[0]].n_priced > 0
