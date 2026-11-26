"""Wiring of the agent: real modules when they import, fakes behind USE_FAKES=1."""
from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from app.agent.llm import LLMClient
from app.agent.loop import Agent
from app.agent.memory import DialogStore

load_dotenv()
log = logging.getLogger("podbor.deps")

CATALOG_PATH = os.getenv("CATALOG_PATH", "var/catalog.sqlite")
DIALOGS_PATH = os.getenv("DIALOGS_PATH", "var/dialogs.sqlite")
KP_DIR = os.getenv("KP_DIR", "var/kp")

WIRING: dict[str, str] = {}


def _fakes() -> tuple[Any, Any, Any]:
    from tests.fakes import FakeCatalog, FakeKB, FakeKP
    return FakeCatalog(), FakeKB(), FakeKP(Path(KP_DIR))


def build_ports() -> tuple[Any, Any, Any]:
    """Return (catalog, kb, kp_builder). Each port falls back to its fake only with USE_FAKES=1."""
    use_fakes = os.getenv("USE_FAKES") == "1"
    fake_catalog, fake_kb, fake_kp = _fakes() if use_fakes else (None, None, None)
    catalog = kb = kp = None
    if not use_fakes:
        from app.catalog.store import Catalog  # noqa: PLC0415  (module A)
        from app.api.catalog_reload import ReloadingCatalog  # noqa: PLC0415  (reopens after a feed refresh)
        if not Path(CATALOG_PATH).exists():
            raise RuntimeError(f"{CATALOG_PATH} missing: run `make ingest` or start with USE_FAKES=1")
        catalog = ReloadingCatalog(CATALOG_PATH, Catalog)
        WIRING["catalog"] = "real"
    else:
        try:
            from app.catalog.store import Catalog  # noqa: PLC0415
            if Path(CATALOG_PATH).exists():
                catalog = Catalog(CATALOG_PATH)
                WIRING["catalog"] = "real"
        except Exception as e:  # module A not ready
            log.warning("catalog fake: %s", e)
    if catalog is None:
        catalog, WIRING["catalog"] = fake_catalog, "fake"
    else:
        _attach_needs(catalog)
    try:
        from app.kb.kb import KnowledgeBase  # noqa: PLC0415  (module D)
        kb, WIRING["kb"] = KnowledgeBase(db_path=DIALOGS_PATH), "real"
    except Exception as e:
        if not use_fakes:
            raise
        log.warning("kb fake: %s", e)
        kb, WIRING["kb"] = fake_kb, "fake"
    try:
        from app.kp.kp import build_kp  # noqa: PLC0415  (module D)
        kp, WIRING["kp"] = _kp_adapter(build_kp), "real"
    except Exception as e:
        if not use_fakes:
            raise
        log.warning("kp fake: %s", e)
        kp, WIRING["kp"] = fake_kp, "fake"
    return catalog, kb, kp


def _kp_adapter(build_kp: Any) -> Any:
    """Turn the agent's rows into KPItem and call build_kp of module D; return the PDF path."""
    from app.kp.kp import KPItem  # noqa: PLC0415

    def call(items, client_name, payment_terms, delivery_term, valid_until):
        kp_items = [KPItem(article=i["article"], name=i["name"], quantity=int(i["quantity"]),
                           unit_price=i["price"]) for i in items]
        res = build_kp(kp_items, client_name=client_name, payment_terms=payment_terms,
                       delivery_term=delivery_term, valid_until=valid_until, out_dir=KP_DIR)
        return getattr(res, "path", res)
    return call


def _attach_needs(catalog: Any) -> None:
    """Give the agent the full need map for the cached prompt part (module A keeps it in needs.yaml)."""
    if hasattr(catalog, "needs"):
        return
    try:
        from app.catalog.needs import load_needs  # noqa: PLC0415
        catalog.needs = load_needs
    except Exception as e:
        log.warning("no need map: %s", e)


def build_agent() -> Agent:
    catalog, kb, kp = build_ports()
    return Agent(llm=LLMClient(), catalog=catalog, kb=kb, kp_builder=kp, store=DialogStore(DIALOGS_PATH))
