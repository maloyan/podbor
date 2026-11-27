"""Wiring of the agent: real modules when they import, fakes behind USE_FAKES=1."""
from __future__ import annotations

import logging
import os
import re
import sqlite3
from datetime import date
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
        kp, WIRING["kp"] = _kp_adapter(build_kp, catalog), "real"
    except Exception as e:
        if not use_fakes:
            raise
        log.warning("kp fake: %s", e)
        kp, WIRING["kp"] = fake_kp, "fake"
    return catalog, kb, kp


def card_vats(catalog: Any, items: list[dict]) -> dict[str, Any]:
    """{offer_id: (hasVat, vatPercents) or None}: the VAT of each row from its product card (app/pages/vat.py).
    Page cache first, then one fetch per missing offer inside KP_VAT_BUDGET_S (default 1.5 s) for the whole КП.
    KP_VAT=0 or PAGES_ENABLED=0 turns it off (all unknown: the КП says «НДС уточнит менеджер»). Never raises."""
    oids = [str(i.get("offer_id") or "") for i in items]
    if catalog is None or os.getenv("KP_VAT", "1") == "0" or os.getenv("PAGES_ENABLED", "1") == "0":
        return {}
    try:
        from app.pages.vat import VatCache, lookup_vat  # noqa: PLC0415
        urls = {}
        for oid in oids:
            off = catalog.get_offer(oid) if oid else None
            url = off.get("url") if isinstance(off, dict) else getattr(off, "url", None)
            urls[oid] = url if isinstance(url, str) else None
        return lookup_vat(urls, VatCache(os.getenv("PAGES_PATH", "var/pages.sqlite")),
                          budget_s=float(os.getenv("KP_VAT_BUDGET_S", "1.5")))
    except Exception as e:  # noqa: BLE001  the VAT note never blocks a КП
        log.warning("kp vat lookup failed: %s", type(e).__name__)
        return {}


def _kp_adapter(build_kp: Any, catalog: Any = None) -> Any:
    """Turn the agent's rows into KPItem and call build_kp of module D; return the PDF path.
    With a catalog: each row also gets the VAT of its product card when it is known in time (card_vats)."""
    from app.kp.kp import KPItem  # noqa: PLC0415

    def call(items, client_name, payment_terms, delivery_term, valid_until, discount=None, customer=None,
             approved=False):
        vats = card_vats(catalog, items)
        kp_items = [KPItem(article=i["article"], name=i["name"], quantity=int(i["quantity"]),
                           unit_price=i["price"], note=i.get("note"),
                           card_vat=vats.get(str(i.get("offer_id") or ""))) for i in items]
        res = build_kp(kp_items, client_name=client_name, payment_terms=payment_terms,
                       delivery_term=delivery_term, valid_until=valid_until, out_dir=KP_DIR,
                       price_date=catalog_price_date(CATALOG_PATH), discount=discount, customer=customer,
                       approved=approved)
        return getattr(res, "path", res)
    return call


def catalog_price_date(db_path: str, feed_path: str | None = None) -> date | None:
    """Date of the prices in the КП = the feed date of the loaded catalog.

    Order: `meta.feed_date` of the catalog (written by the daily refresh), else the `<yml_catalog date>` of the
    feed file the catalog was built from (FEED_PATH, default data/feed.xml), else the build date of the catalog
    file (its modification time)."""
    raw = None
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            row = con.execute("SELECT value FROM meta WHERE key='feed_date'").fetchone()
        finally:
            con.close()
        raw = row[0] if row and row[0] else None
    except sqlite3.Error:
        raw = None
    if raw is None:
        fp = Path(feed_path or os.getenv("FEED_PATH", "data/feed.xml"))
        if fp.exists():
            m = re.search(r'<yml_catalog[^>]*\bdate="([^"]+)"', fp.open("rb").read(4096).decode("utf-8", "replace"))
            raw = m.group(1) if m else None
    if raw:
        try:
            return date.fromisoformat(raw[:10])
        except ValueError:
            pass
    p = Path(db_path)
    return date.fromtimestamp(p.stat().st_mtime) if p.exists() else None


def _attach_needs(catalog: Any) -> None:
    """Give the agent the full need map for the cached prompt part (module A keeps it in needs.yaml)."""
    if hasattr(catalog, "needs"):
        return
    try:
        from app.catalog.needs import load_needs  # noqa: PLC0415
        catalog.needs = load_needs
    except Exception as e:
        log.warning("no need map: %s", e)


def build_pages() -> Any:
    """Product page reader (tool product_page): PAGES_PATH cache, PAGES_ENABLED=0 turns it off."""
    if os.getenv("PAGES_ENABLED", "1") == "0":
        return None
    try:
        from app.agent.pagetool import PageReader  # noqa: PLC0415
        from app.pages import ProductPages  # noqa: PLC0415
        WIRING["pages"] = "real"
        return PageReader(ProductPages(os.getenv("PAGES_PATH", "var/pages.sqlite")))
    except Exception as e:  # the agent works with no product pages
        log.warning("no product pages: %s", e)
        WIRING["pages"] = "off"
        return None


def build_agent() -> Agent:
    catalog, kb, kp = build_ports()
    from app.agent.llm_gigachat import make_llm  # noqa: PLC0415  (LLM_PROVIDER=gigachat -> GigaChatClient)
    store = DialogStore(DIALOGS_PATH)
    try:  # retention (DIALOG_RETENTION_DAYS, default 0 = keep): once at start; `python -m app.api.purge` for cron
        from app.api.purge import purge  # noqa: PLC0415
        purge(store)
    except Exception as e:  # noqa: BLE001  retention never blocks the start
        log.warning("retention purge failed: %s", e)
    agent = Agent(llm=make_llm(), catalog=catalog, kb=kb, kp_builder=kp, store=store, pages=build_pages())
    from app.agent.llm_contour import Contours  # noqa: PLC0415  (cloud | ru, fixed per dialog)
    agent.contours = Contours(lambda: agent.llm)
    return agent
