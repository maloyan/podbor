"""Wave 14, round R05 item 2: a unit word of the client that differs from the offer's unit is never the quantity.

Eight phrases (cores, VMs, PCs, users, servers, mailboxes) against eight offers of different unit kinds. The unit
kinds are the ones of the feed offers named in each row's comment (var/catalog.sqlite, units.py)."""
from __future__ import annotations

import pytest

from app.agent import tools as T
from app.agent.checker import Seen


class _Store:
    def messages(self, _):
        return []


def ctx_for(text: str):
    return T.ToolContext(catalog=None, kb=None, kp_builder=None, store=_Store(), dialog_id="d", seen=Seen(),
                         picks={}, client_text=text, dialog_slots={})


def offer(kind: str, price_unit: str = "per_unit", name: str = "X") -> dict:
    return {"offer_id": "x", "unit_kind": kind, "price_unit": price_unit, "display_name": name}


# (phrase, offer, quantity the old code took, expected (quantity, ask))
CASES = [
    # UserGate NGFW С100: a hardware ПАК, one piece; «16 ядер» is no count of pieces
    ("usergate ngfw 16 ядер", offer("piece", name="ПАК UserGate NGFW С100"), 16, (1, True)),
    # the same on the real offer 528070: unit kind «user» from «…по срокам и пользователям», the count sits next to the
    # product name («usergate ngfw 16»), so the «own count» branch had taken it
    ("добрый день. интересует стоимость usergate ngfw 16 ядер",
     offer("user", name="ПАК UserGate NGFW С100 без ограничений по сроку и пользователям"), 16, (1, True)),
    # a per-server licence and «20 ПК»
    ("нужна лицензия на 20 ПК", offer("server"), 20, (1, True)),
    # a per-PC licence and «до 10 ВМ»
    ("защита для серверов, до 10 ВМ", offer("workstation"), 10, (1, True)),
    # a per-PC licence and «16 ядер»
    ("лицензия на 16 ядер", offer("workstation"), 16, (1, True)),
    # a per-mailbox licence and «3 сервера»
    ("почта, 3 сервера", offer("mailbox"), 3, (1, True)),
    # the SAME unit passes: 50 PCs for a per-PC licence
    ("защита на 50 ПК", offer("workstation"), 50, (50, False)),
    # people for a per-node licence (Kaspersky node = any protected device): stays, the demo flow
    ("защитить почту и файлы на 50 сотрудников", offer("node"), 50, (50, False)),
    # mailboxes for a per-user licence
    ("25 почтовых ящиков", offer("user"), 25, (25, False)),
]


@pytest.mark.parametrize("phrase,off,q,expected", CASES, ids=[c[0][:30] for c in CASES])
def test_unit_word_must_match_the_offer_unit(phrase, off, q, expected):
    assert T.unit_quantity(ctx_for(phrase), off, q) == expected


def test_client_units_reads_vm():
    assert any(k == "vm" and n == 10 for n, _, k in T.client_units("до 10 ВМ на сервере"))
    assert any(k == "vm" and n == 4 for n, _, k in T.client_units("4 виртуальные машины"))
