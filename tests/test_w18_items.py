"""Wave 18 (regression pass): a per-unit card the model did not price, and the client counted cores (j14-101417)."""
from __future__ import annotations

from pathlib import Path

import pytest

from app.agent import tools as T
from app.agent.checker import Seen
from app.agent.memory import DialogStore
from tests.fakes import FakeKB, FakeKP, ScriptedLLM

DB = Path(__file__).resolve().parent.parent / "var" / "catalog.sqlite"
real = pytest.mark.skipif(not DB.exists(), reason="needs var/catalog.sqlite")


@real
@pytest.mark.parametrize("text,want", [
    ("добрый день. интересует стоимость usergate ngfw 16 ядер", 1),  # cores are no count of this ПАК
    ("интересует стоимость usergate ngfw", None),                     # no count: the card stays unpriced
])
def test_core_count_prices_one_unit(tmp_path, text, want):
    from app.agent.loop import Agent
    from app.catalog.store import Catalog

    st = DialogStore(tmp_path / "d.sqlite")
    agent = Agent(llm=ScriptedLLM([]), catalog=Catalog(str(DB)), kb=FakeKB(), kp_builder=FakeKP(tmp_path / "kp"),
                  store=st, log_dir=tmp_path / "logs")
    did = st.create()
    ctx = T.ToolContext(catalog=agent.catalog, kb=FakeKB(), kp_builder=None, store=st, dialog_id=did, seen=Seen(),
                        picks={}, client_text=text)
    agent._unit_fix(ctx, ["528070"])
    got = (ctx.picks.get("528070") or {}).get("quantity")
    assert (int(got) if got is not None else None) == want
