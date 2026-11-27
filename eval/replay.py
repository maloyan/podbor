"""Replay of the 495 real client requests (data/chats) as the FIRST message of a new dialog, plus an optional
second client turn, and a summary with numbers and catalog names only.

    # 1. replay (each record = one new dialog, the record's page URL is the page context, as the widget sends it)
    uv run python -m eval.replay --base-url http://127.0.0.1:8096 --out eval/runs/replay_2026-11-27.jsonl \
        --concurrency 4 [--limit N] [--resume]
    # 2. optional: one more client turn for the records that got a clarifying question (rule-based client, no model)
    uv run python -m eval.replay --base-url http://127.0.0.1:8096 --out eval/runs/replay_2026-11-27.jsonl --followup
    # 3. summary for git (numbers, record ids, codes, catalog names; never the request text)
    uv run python -m eval.replay --summarize eval/runs/replay_2026-11-27.jsonl --out eval/replay_summary.json \
        [--dialogs var/dialogs_replay.sqlite]   # tool args of an older run file (before args were kept)
    # partial rerun of some records (appends rows; the last row of a record wins), then compare two runs
    uv run python -m eval.replay --base-url ... --out eval/runs/replay_w10.jsonl --ids 101838,102883 [--ids-file f]
    uv run python -m eval.replay --compare eval/runs/replay_w9.jsonl eval/runs/replay_w10.jsonl

The run file holds dialog text and dialog keys: keep it under eval/runs/ or var/ (both gitignored).
The summary is checked before the write (leak_problems): a string longer than 80 characters must be a catalog name,
and no text may repeat a 25-character run of the chat files. The manager screen shows the summary
(GET /api/manager/replay, tab «Спрос и разбор 495 обращений»); docs/REPLAY.md is built from it (tools/replay_doc.py).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sqlite3
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlparse

from eval.checks import REFUSAL_RE, check_card
from eval.tools.chat_records import Record, first_message, load_records

ROOT = Path(__file__).resolve().parents[1]
SUMMARY_PATH = ROOT / "eval" / "replay_summary.json"
CATALOG_DB = os.getenv("CATALOG_PATH", "var/catalog.sqlite")
KB_ENTRIES = ROOT / "app" / "kb" / "entries.yaml"
TOTAL_RECORDS = 495
OUTCOMES = ("offer", "question", "kb", "handoff", "refusal", "unpriced_card", "timeout_fallback", "degraded", "error",
            "other")
# answered in turn 1 with no person: the dialog is closed (offer, kb answer, refusal of an off-topic request)
CLOSED = ("offer", "kb", "refusal")
# rule-based second client turn (no model): the four slots a clarifying question usually asks for
FOLLOWUP_TEXT = "10 лицензий, новая покупка, срок 1 год, для юридического лица"
# the shop owner's baselines (kick-off 2026-11-26): «500 × 30 минут», managers answer after about 2 minutes
MINUTES_PER_REQUEST = 30
FIRST_ANSWER_WAIT_MIN = 2
BIG_TOTAL = Decimal(1_000_000)
# the turn deadline of the agent (app/agent/loop.py TURN_DEADLINE_S); an answer this close to it with no card and low
# confidence is the generic fallback of the turn cap, not a clarifying question
TURN_DEADLINE_MS = int(float(os.getenv("TURN_DEADLINE_S", "16")) * 1000)
DEADLINE_MARGIN_MS = 300
ANSWER_CUT = 600  # turn_row keeps this many characters of the answer text
# step args kept in the run file: catalog ids and the product phrase of the code prefetch, nothing else
STEP_ARG_KEYS = ("line_id", "offer_id", "code")
LONG_STR = 80
CHAT_RUN = 25


# ---------------------------------------------------------------- classification by code
def _dec(x: Any) -> Decimal | None:
    try:
        return Decimal(str(x)) if x not in (None, "") else None
    except InvalidOperation:
        return None


def ends_with_question(text: str | None) -> bool:
    """The answer ends with a question (its last sentence asks the client): the dialog stays open."""
    return bool(re.search(r"\?[\s)»\"'.]*$", (text or "").strip()))


def _partial_texts() -> tuple[str, ...]:
    """The generic texts of the turn cap (app/agent/prompts.py), as the agent writes them."""
    try:
        from app.agent import prompts  # noqa: PLC0415
        return tuple(t[:40] for t in (prompts.PARTIAL_TEXT_OPERATOR, prompts.PARTIAL_TEXT_OPERATOR_EN))
    except Exception:  # noqa: BLE001  the summary works without the agent package
        return ("Точный ответ на этот вопрос даст оператор",)


def is_timeout_fallback(text: str | None, cards: list, path: str | None, confidence: str | None,
                        t_answer_ms: int | None, deadline: bool = False) -> bool:
    """The old generic fallback after the turn deadline or the step cap: no card, and either a «deadline» step or flag,
    the generic operator text of the turn cap, or a low-confidence answer at the deadline. The new code answer of the
    deadline (path `deadline_code`) is a real answer and is classified as usual."""
    if cards or path == "deadline_code":
        return False
    if deadline or (path or "").startswith("deadline"):
        return True
    if (text or "").strip().startswith(_partial_texts()):
        return True
    return confidence == "low" and (t_answer_ms or 0) >= TURN_DEADLINE_MS - DEADLINE_MARGIN_MS


def classify(r: dict) -> tuple[str, str | None]:
    """(outcome, hand-off code) of one turn from the SSE answer and done events; no text heuristics beyond «?»."""
    a = r.get("answer")
    if r.get("error") or not a:
        return "error", None
    if a.get("handoff"):
        return "handoff", a.get("handoff_code") or "unknown"
    done = r.get("done") or {}
    if done.get("degraded"):
        return "degraded", None
    cards = a.get("cards") or []
    if any((_dec(c.get("price")) or 0) > 0 for c in cards):
        return "offer", None
    if cards:
        return "unpriced_card", None
    text = a.get("text") or ""
    deadline = any(s.get("tool") == "deadline" for s in r.get("steps") or [])
    if is_timeout_fallback(text, cards, done.get("path") or a.get("path"), a.get("confidence"), r.get("t_answer_ms"),
                           deadline):
        return "timeout_fallback", None
    if any(str(s.get("id", "")).startswith(("kb:", "kbm:")) for s in a.get("sources") or []):
        # a knowledge base answer that ends with a question is a clarifying question: the dialog is not closed
        return ("question" if ends_with_question(text) else "kb"), None
    if "?" in text or a.get("quick_replies"):  # same order as eval/first_turn.py: a question keeps the dialog open
        return "question", None
    if REFUSAL_RE.search(text):
        return "refusal", None
    return "other", None


def row_outcome(row: dict) -> str:
    """The outcome of a run-file row under the rules of today: rows written before 2026-11-27 carry the old classes
    (a kb answer ending with a question counted as «kb», the deadline fallback as «question»)."""
    o = row.get("outcome")
    if o in ("error", "handoff", "degraded", "offer", "unpriced_card", "timeout_fallback"):
        return o
    text = row.get("answer_text") or ""
    if is_timeout_fallback(text, row.get("cards") or [], row.get("path"), row.get("confidence"),
                           row.get("t_answer_ms"), bool(row.get("deadline"))):
        return "timeout_fallback"
    if o == "kb":
        ends = row.get("ends_question")
        if ends is None:  # older row: the text is cut at ANSWER_CUT characters, its end is known only when shorter
            ends = len(text) < ANSWER_CUT and ends_with_question(text)
        return "question" if ends else "kb"
    return o or "other"


def step_args(s: dict) -> dict:
    """The catalog ids of a tool call (line_id, offer_id, a hand-off code) and the product phrase of a code search."""
    a = s.get("args") if isinstance(s.get("args"), dict) else {}
    out = {k: str(a[k])[:120] for k in STEP_ARG_KEYS if a.get(k) not in (None, "")}
    if s.get("tool") == "catalog_search" and (a.get("_by") == "code" or s.get("by") == "code") and a.get("query"):
        out["query"] = str(a["query"])[:120]
    return out


def path_class(done: dict | None) -> str:
    calls = int(((done or {}).get("usage") or {}).get("calls") or 0)
    return "no_model" if calls == 0 else "one_call" if calls == 1 else "multi"


def turn_row(rec: Record, r: dict, kind: str, sent: str) -> dict:
    a = r.get("answer") or {}
    done = r.get("done") or {}
    usage = done.get("usage") or {}
    outcome, code = classify(r)
    return {
        "kind": kind, "record": rec.id, "category": rec.category, "page_url": rec.page_url, "sent": sent,
        "outcome": outcome, "handoff_code": code, "dialog_id": r.get("dialog_id"), "dialog_key": r.get("dialog_key"),
        "cards": a.get("cards") or [], "kp": bool(a.get("kp_url")),
        "sources": [{"id": s.get("id"), "title": s.get("title")} for s in a.get("sources") or []],
        "steps": [{"tool": s.get("tool"), "by": s.get("by"), "result": str(s.get("result_summary") or "")[:120],
                   **({"args": step_args(s)} if step_args(s) else {})}
                  for s in r.get("steps") or []],
        "answer_text": (a.get("text") or "")[:ANSWER_CUT], "confidence": a.get("confidence"),
        "ends_question": ends_with_question(a.get("text")),
        "deadline": any(s.get("tool") == "deadline" for s in r.get("steps") or []),
        "t_first_ms": r.get("t_first_ms"), "t_first_step_ms": r.get("t_first_work_ms"),
        "t_answer_ms": r.get("t_answer_ms"), "t_total_ms": r.get("t_total_ms"),
        "calls": int(usage.get("calls") or 0), "tokens_in": int(usage.get("tokens_in") or 0),
        "tokens_out": int(usage.get("tokens_out") or 0), "tokens_cached": int(usage.get("tokens_cached") or 0),
        "cost_rub": float(usage.get("cost_rub") or 0.0), "path": done.get("path"), "path_class": path_class(done),
        "error": r.get("error"),
    }


# ---------------------------------------------------------------- run file
def read_run(path: str | Path) -> list[dict]:
    rows = []
    p = Path(path)
    if not p.exists():
        return rows
    for ln in p.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(ln))
        except json.JSONDecodeError:
            continue
    return rows


def latest(rows: list[dict], kind: str) -> dict[str, dict]:
    """Last row of a kind per record (a rerun of a record replaces the earlier row)."""
    out: dict[str, dict] = {}
    for r in rows:
        if r.get("kind") == kind and r.get("record"):
            out[r["record"]] = r
    return out


def append(path: Path, row: dict) -> None:
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def spread(items: list, n: int) -> list:
    if n >= len(items):
        return list(items)
    step = len(items) / n
    return [items[int(i * step)] for i in range(n)]


async def _server_meta(api) -> dict | None:
    health = await api.healthz()
    if health is None:
        return None
    commit = None
    try:
        st, body = await api.fetch("/version")
        commit = json.loads(body).get("commit") if st == 200 else None
    except (ValueError, AttributeError):
        commit = None
    return {"kind": "meta", "model": health.get("model"), "mode": health.get("mode"), "commit": commit,
            "date": datetime.now().astimezone().isoformat(timespec="seconds"), "base_url": api.base}


async def _unanswered(api, path: Path) -> None:
    """Dialog ids that the server logged as «no knowledge base answer» (GET /api/manager/unanswered)."""
    if not api.token:
        return
    try:
        r = await api.http.get(f"{api.base}/api/manager/unanswered", headers={"X-Manager-Token": api.token}, timeout=20)
        ids = sorted({str(i.get("dialog_id")) for i in r.json().get("items", []) if i.get("dialog_id")}) \
            if r.status_code == 200 else []
    except Exception:  # noqa: BLE001  optional: the summary also uses the kb_search steps
        ids = []
    if ids:
        append(path, {"kind": "unanswered", "dialog_ids": ids})


async def run_replay(a: argparse.Namespace) -> int:
    from eval.client import ApiClient  # noqa: PLC0415

    out = Path(a.out)
    if out.exists() and not (a.resume or a.followup or a.ids):
        print(f"{out} exists: pass --resume to continue it, or choose another --out")
        return 2
    out.parent.mkdir(parents=True, exist_ok=True)
    api = ApiClient(a.base_url, manager_token=os.getenv("MANAGER_TOKEN"))
    meta = await _server_meta(api)
    if meta is None:
        print(f"server not reachable at {a.base_url}/healthz")
        await api.close()
        return 2
    append(out, meta)
    recs = {r.id: r for r in load_records()}
    rows = read_run(out)
    sem = asyncio.Semaphore(a.concurrency)
    t0 = time.monotonic()
    if a.followup:
        first = latest(rows, "turn1")
        done2 = latest(rows, "turn2")
        todo = [r for rid, r in first.items() if row_outcome(r) == "question" and rid not in done2 and r.get("dialog_id")]
        if a.ids:
            todo = [r for r in first.values() if r["record"] in a.ids and r.get("dialog_id")]
        if a.limit is not None:
            todo = todo[: a.limit]
        print(f"followup: {len(todo)} dialogs with a clarifying question")

        async def two(row: dict) -> None:
            if row.get("dialog_key"):
                api.keys[row["dialog_id"]] = row["dialog_key"]
            async with sem:
                r = await api.turn(row["dialog_id"], FOLLOWUP_TEXT, recs[row["record"]].page_url or None)
            t = turn_row(recs[row["record"]], r, "turn2", FOLLOWUP_TEXT)
            append(out, t)
            print(f"{t['record']} turn2 {t['outcome']} {t['handoff_code'] or ''}", flush=True)

        await asyncio.gather(*(two(r) for r in todo))
    else:
        done = latest(rows, "turn1")
        todo = [r for r in recs.values() if r.id not in done or (a.retry_errors and done[r.id]["outcome"] == "error")]
        if a.ids:  # a partial rerun: these records run again even when the file has them (the last row wins)
            missing = sorted(a.ids - set(recs))
            if missing:
                print(f"unknown record ids: {', '.join(missing)}")
            todo = [r for r in recs.values() if r.id in a.ids]
        if a.limit is not None:
            todo = spread(todo, a.limit)
        print(f"{len(done)} done, {len(todo)} to run")

        async def one(rec: Record) -> None:
            msg = first_message(rec.text)
            async with sem:
                r = await api.turn(None, msg, rec.page_url or None)
            t = turn_row(rec, r, "turn1", msg)
            append(out, t)
            print(f"{rec.id} {t['outcome']} {t['handoff_code'] or ''} {t['t_answer_ms']} ms", flush=True)

        await asyncio.gather(*(one(r) for r in todo))
    await _unanswered(api, out)
    await api.close()
    print(f"elapsed {time.monotonic() - t0:.0f} s; summarize: python -m eval.replay --summarize {out}")
    return 0


# ---------------------------------------------------------------- catalog side of the summary
class CatalogView:
    """Read-only lookups for the summary: offer -> line, line titles, vendor slugs, product_state, outside_class."""

    def __init__(self, db: str | Path = CATALOG_DB):
        self.path = str(db)
        self.con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, check_same_thread=False)
        self.slugs = {r[0]: r[1] for r in self.con.execute(
            "SELECT DISTINCT vendor_slug, vendor FROM lines WHERE vendor_slug IS NOT NULL AND vendor_slug != ''")}
        self._cat = None

    @property
    def cat(self):
        if self._cat is None:
            from app.catalog.store import Catalog  # noqa: PLC0415
            self._cat = Catalog(self.path)
        return self._cat

    def offer(self, oid: str) -> dict | None:
        r = self.con.execute("SELECT id, line_id, vendor, vendor_slug, price_num, url FROM offers WHERE id=?",
                             (str(oid),)).fetchone()
        return dict(zip(("offer_id", "line_id", "vendor", "vendor_slug", "price", "url"), r)) if r else None

    def offer_by_url(self, url: str) -> dict | None:
        """The offer of a product page URL (the record's page), by the URL or by the trailing offer id."""
        u = (url or "").split("?")[0].split("#")[0]
        if not u:
            return None
        base = u.rstrip("/")
        r = self.con.execute("SELECT id FROM offers WHERE url IN (?, ?) LIMIT 1", (base, base + "/")).fetchone()
        if r is None:
            m = re.search(r"-(\d{3,8})/?$", u)
            r = (m.group(1),) if m else None
            if r is not None:
                # «/microsoft-office-dlya-doma-i-biznesa-2024/» ends with a year, not an offer id: the trailing number
                # counts only when that offer's own URL ends with the same slug
                o = self.offer(r[0])
                slug = base.rsplit("/", 1)[-1]
                if not o or not (o.get("url") or "").rstrip("/").endswith("/" + slug):
                    return None
                return o
        return self.offer(r[0]) if r else None

    def line(self, lid: str) -> dict | None:
        r = self.con.execute("SELECT line_id, title, vendor, vendor_slug, n_offers, n_priced FROM lines WHERE line_id=?",
                             (lid,)).fetchone()
        if not r:
            return None
        d = dict(zip(("line_id", "name", "vendor", "vendor_slug", "n_offers", "n_priced"), r))
        u = self.con.execute("SELECT url FROM offers WHERE line_id=? AND url != '' ORDER BY price_num IS NULL, "
                             "length(url) LIMIT 1", (lid,)).fetchone()
        d["url"] = u[0] if u and len(u[0]) <= LONG_STR else None
        return d

    def url_vendor(self, url: str) -> str | None:
        """Vendor slug named by the page URL (store.softline.ru/<vendor>/<product>/), when it is a catalog vendor."""
        p = urlparse(url or "")
        parts = [x for x in p.path.split("/") if x]
        if "softline" not in p.netloc or len(parts) < 2:
            return None
        return parts[0] if parts[0] in self.slugs else None


SERVICE_PAGES = {"search", "basket", "writeorder", "createorder", "contacts", "blog", "delivery_info", "personal",
                 "order", "news", "about", "promo", "sale", "brands", "vendors", "compare", "favorites"}


def is_product_page(url: str) -> bool:
    """store.softline.ru/<vendor>/<product>/: a product page of the shop (not search, basket, blog, a category)."""
    p = urlparse(url or "")
    parts = [x for x in p.path.split("/") if x]
    return p.netloc == "store.softline.ru" and len(parts) == 2 and parts[0] not in SERVICE_PAGES


def feed_gap(url: str, cv: "CatalogView") -> bool:
    """A product page of the shop that the feed does not hold: the page's offer id is not in the feed, or the page's
    vendor has no line in the feed. A family page of a catalog vendor («/astralinux/astra-linux-special-edition/»)
    is not a gap: the feed lists its variants under other URLs."""
    if not is_product_page(url):
        return False
    parts = [x for x in urlparse(url).path.split("/") if x]
    m = re.search(r"-(\d{5,8})$", parts[1])
    if m:
        return cv.offer(m.group(1)) is None
    return parts[0] not in cv.slugs


def shop_url(url: str) -> str | None:
    """The public shop URL with no query string and no fragment, or None when longer than 80 characters."""
    p = urlparse(url or "")
    u = f"https://{p.netloc}{p.path}"
    return u if len(u) <= LONG_STR else None


def kb_titles() -> dict[str, str]:
    import yaml  # noqa: PLC0415
    try:
        entries = yaml.safe_load(KB_ENTRIES.read_text(encoding="utf-8")) or []
    except OSError:
        return {}
    return {f"kb:{e['id']}": (e.get("question_forms") or [e["id"]])[0] for e in entries}


def agent_ids(row: dict) -> dict:
    """What the agent itself looked at in turn 1: line ids and offer ids of its tool calls, the product phrase of the
    code prefetch (the first code catalog_search). From the step args of the run row (or of the dialog store)."""
    lines, offers, query = [], [], None
    for s in row.get("steps") or []:
        a = s.get("args") or {}
        if a.get("line_id"):
            lines.append(a["line_id"].split(":")[0].strip())
        if a.get("offer_id"):
            offers.append(a["offer_id"])
        if a.get("query") and query is None:
            query = a["query"]
    offers += [str(c.get("offer_id")) for c in row.get("cards") or [] if c.get("offer_id")]
    return {"lines": list(dict.fromkeys(lines)), "offers": list(dict.fromkeys(offers)), "query": query}


def demand_of(rec: Record, row: dict, cv: CatalogView) -> dict:
    """What the client asked, from the agent's own results (not from a lookup of the whole message, which says «not in
    catalog» for almost every record): the lines and offers of its tool calls and cards, the page offer when the page
    is a product page, and outside_class / product_state only on the product phrase that the prefetch extracted."""
    ids = agent_ids(row)
    page = cv.offer_by_url(rec.page_url) if is_product_page(rec.page_url) else None
    lines = []
    for oid in ids["offers"]:
        o = cv.offer(oid)
        if o and o["line_id"]:
            lines.append(o["line_id"])
    lines += ids["lines"]
    lines = [lid for lid in dict.fromkeys(lines) if cv.line(lid)]
    st, out = {"state": None}, None
    if ids["query"]:
        try:
            st = cv.cat.product_state(ids["query"])
            out = cv.cat.outside_class(ids["query"])
        except Exception:  # noqa: BLE001  the demand tables are optional
            st, out = {"state": None}, None
    return {"page_line": page["line_id"] if page else None, "url_vendor": cv.url_vendor(rec.page_url),
            "agent_lines": lines, "query": bool(ids["query"]),
            "state": st.get("state"), "state_line": st["line"].line_id if st.get("line") is not None else None,
            "state_vendor": st["vendor"].vendor if st.get("vendor") is not None else None,
            "outside": {"product": out.product, "vendor": out.vendor, "class_id": out.class_id,
                        "class_title": out.class_title} if out else None}


# ---------------------------------------------------------------- oracle «true success» (rules, an estimate)
# The rules of the analyst's code oracle (research/REPLAY_TRIAGE_2026-11-27.md, section 2), conservative on purpose:
# a record whose right outcome code cannot tell stays «unclear» and is not judged.
ORACLE_CLASSES = ("offer", "offer_or_question", "handoff", "kb", "unclear")
ORACLE_RIGHT = {"offer": {"offer"}, "offer_or_question": {"offer", "question"}, "handoff": {"handoff"},
                "kb": {"kb"}}
PRICE_ASK = re.compile(r"сколько\s+(?:\w+\s+){0,3}сто|стоимост|цен[аыуе]\b|цены|прайс|почём|почем|price|cost|"
                       r"купить|приобрес|приобрет|заказать|закуп|оформить|в\s+наличии|наличи|есть\s+ли|есть\s+у\s+вас|"
                       r"продаете|продаёте|интересует|нужн[аоы]?\b|нужен|требуется|счет|счёт|кп\b|коммерческ", re.I)
# wave 13, item 8: the knowledge-base class needs a how-to / order / key / invoice / documents intent. A product
# question that only holds a weak word (установ, договор, реквизит, НДС, оплата) is not a knowledge-base question.
KB_Q = re.compile(r"ключ|активац|скачат|дистрибутив|доставк|получ\w+\s+(?:лиценз|ключ|товар)|заказ\s*№|"
                  r"статус\w*\s+заказ|закрывающ|упд|акт\b|возврат|личн\w+\s+кабинет|"
                  r"как\s+(?:оформить|купить|оплатить)|счет[- ]оферт", re.I)
KB_WEAK = re.compile(r"оплат|ндс", re.I)
KB_HOWTO = re.compile(r"как\s+(?:оплат|получ|оформ|купить|скач|актив)|не\s+(?:пришл|приш[её]л|получ)|где\s+(?:ключ|скач|взять)|"
                      r"когда\s+(?:придет|придёт|будет)|куда\s+(?:придет|придёт)|что\s+делать", re.I)


def kb_intent(msg: str) -> bool:
    """True when the message is a how-to / order / key / invoice / documents question with no product to price
    (no article code). A strong word is enough; a weak word (оплата, НДС) needs a how-to phrase."""
    from app.agent.loop import article_codes  # noqa: PLC0415
    if article_codes(msg):
        return False
    return bool(KB_Q.search(msg)) or (bool(KB_WEAK.search(msg)) and bool(KB_HOWTO.search(msg)))


class Oracle:
    """oracle_class(message, page URL) by code: «offer» (a price or buy ask on a priced product the code can name),
    «handoff» (tender, deferral, operator, complaint words, a discount above 5 %, or the named line has no price),
    «kb» (order, key, invoice, delivery or VAT words with no product to price), «offer_or_question» (a priced family
    line from the page, quantity may be needed), else «unclear»."""

    def __init__(self, cv: "CatalogView"):
        from app.agent import policy  # noqa: PLC0415
        from app.agent import prefetch as pf  # noqa: PLC0415
        from app.agent.loop import Agent  # noqa: PLC0415
        from app.catalog.search import cyr2lat  # noqa: PLC0415
        self.cv, self.pf, self.policy, self.translit = cv, pf, policy, cyr2lat

        class _D:  # Agent.vendors needs only .catalog and ._vendor_idx
            pass
        d = _D()
        d.catalog, d._vendor_idx = cv.cat, None
        try:
            self.vendors = Agent.vendors(d)
        except Exception:  # noqa: BLE001
            self.vendors = {}

    def _page_line(self, url: str) -> dict | None:
        try:
            h = self.cv.cat.lookup([url])[0]
            if getattr(h, "status", None) != "found":
                return None
            ln = getattr(h, "line", None) or next(iter(getattr(h, "lines", None) or []), None)
            return self.cv.line(ln.line_id) if ln is not None else None
        except Exception:  # noqa: BLE001
            return None

    def classify(self, msg: str, url: str) -> str:
        p, cv = self.policy, self.cv
        page = cv.offer_by_url(url) if is_product_page(url) and re.search(r"-\d{4,8}/?$", url or "") else None
        tgt, src, tgt_price = None, None, None
        if page:
            tgt, src, tgt_price = cv.line(page["line_id"]), "page_offer", page["price"]
        pq = self.pf.product_query(msg, self.vendors, self.translit)
        text_line = None
        if pq:
            try:
                for h in cv.cat.search_lines(pq, limit=5):
                    if self.pf.title_matches(h.title, pq) or cv.cat.exactly_named(pq, h):
                        text_line = cv.line(h.line_id)
                        break
            except Exception:  # noqa: BLE001
                text_line = None
        page_line = self._page_line(url) if (not page and is_product_page(url)) else None
        if text_line and tgt and text_line["line_id"] != tgt["line_id"] and text_line["vendor"] != tgt["vendor"]:
            tgt, src = text_line, "text"
        elif not tgt and text_line:
            tgt, src = text_line, "text"
        elif not tgt and page_line:
            tgt, src = page_line, "page_line"
        price_ask, kbq = bool(PRICE_ASK.search(msg)), kb_intent(msg)
        if p.TENDER_RE.search(msg) or p.DEFER_RE.search(msg) or p.wants_operator(msg) or p.is_complaint(msg):
            return "handoff"
        m = re.search(r"(\d+)\s*%", msg)
        if p.discount_ask(msg) and m and int(m.group(1)) > 5:
            return "handoff"
        if tgt and src == "page_offer" and tgt_price and price_ask and not kbq:
            return "offer"
        if tgt and src == "page_offer" and not tgt_price and (tgt.get("n_priced") or 0) == 0 and price_ask:
            return "handoff"
        if tgt and src == "text" and price_ask and not kbq:
            return "offer" if (tgt.get("n_priced") or 0) > 0 else "handoff"
        if tgt and src == "page_line" and price_ask and not kbq and not pq:
            return "offer_or_question" if (tgt.get("n_priced") or 0) > 0 else "handoff"
        if kbq and not (tgt and price_ask):
            return "kb"
        return "unclear"


def true_success(t1: list[dict], recs: dict, cv: "CatalogView | None") -> dict | None:
    """Right outcome of turn 1 by the oracle classes: judged records only (not «unclear»). «оценка по правилам»."""
    if cv is None:
        return None
    try:
        orc = Oracle(cv)
    except Exception as e:  # noqa: BLE001
        print(f"oracle off: {e}", file=sys.stderr)
        return None
    by = {k: Counter() for k in ORACLE_CLASSES}
    wrong: dict[str, list[str]] = defaultdict(list)
    closed_right = 0
    for r in t1:
        rec = recs.get(r["record"])
        if rec is None or r["outcome"] == "error":
            continue
        o = orc.classify(r.get("sent") or first_message(rec.text), rec.page_url)
        by[o]["n"] += 1
        if o == "unclear":
            by[o][r["outcome"]] += 1
            continue
        ok = r["outcome"] in ORACLE_RIGHT[o]
        by[o]["right" if ok else "wrong"] += 1
        closed_right += 1 if ok and r["outcome"] in ("offer", "kb") else 0
        if not ok:
            wrong[f"{o}->{r['outcome']}"].append(r["record"])
    judged = sum(by[k]["n"] for k in ORACLE_RIGHT)
    right = sum(by[k]["right"] for k in ORACLE_RIGHT)
    return {
        "method": "оценка по правилам",
        "note": "code oracle of the replay triage 2026-11-27; unclear = not judged",
        "judged": judged, "right": right, "right_share": round(right / judged, 3) if judged else None,
        "unclear": by["unclear"]["n"],
        "by_class": {k: dict(by[k]) for k in ORACLE_CLASSES if by[k]["n"]},
        "closed_right": closed_right,
        "closed_right_share_of_judged": round(closed_right / judged, 3) if judged else None,
        "wrong": {k: v[:20] for k, v in sorted(wrong.items(), key=lambda kv: -len(kv[1]))},
    }


def local_date(iso: str | None) -> str | None:
    """The run date in the local time of the machine that summarizes (MSK on the team's machines)."""
    try:
        return datetime.fromisoformat(iso).astimezone().date().isoformat() if iso else None
    except ValueError:
        return iso[:10]


def _q(vals: list[float], p: float) -> float | None:
    v = sorted(x for x in vals if x is not None)
    if not v:
        return None
    return round(v[min(len(v) - 1, int(len(v) * p))], 2)


QTY_RE = re.compile(r"(?<![\d.,])\d{1,6}\s*(?:шт|[а-яё]{3,})", re.I)
# a pack offer: «…, на 1024 актива», «на 50 ПК»; one шт. of the price covers N units of the client
PACK_RE = re.compile(r"\bна\s+(\d{1,6})\s+(?:актив|пк\b|компьютер|пользовател|устройств|узл|рабоч|мест|почтов|ящик|"
                     r"сервер|ядр|сотрудник|лиценз|подключ)", re.I)


def _has_qty(text: str) -> bool:
    """The client named a count («30 лицензий», «на 50 ПК», «1024 актива»): numbers followed by a word."""
    from app.agent.tools import client_units  # noqa: PLC0415
    return bool(client_units(text)) or bool(QTY_RE.search(text or ""))


def pack_fact(card: dict, offer_name: str) -> dict | None:
    """Total in the offer's own unit: a pack offer («на 1024 актива») with a card quantity of N or more units
    multiplies the pack price by the client's unit count. One fact «total_unit», ok False in that case."""
    m = PACK_RE.search(offer_name or "")
    try:
        qty = int(card.get("quantity") or 0)
    except (TypeError, ValueError):
        return None
    if not m or int(m.group(1)) <= 1 or qty <= 1 or card.get("total") in (None, ""):
        return None
    n = int(m.group(1))
    # a card may hold several packs (16 packs of 5 for 80 seats): wrong only when the pack price was multiplied
    # by the client's own unit count, i.e. the card quantity equals the count the client named or the pack size
    client_nums = card.get("_client_numbers")  # numbers the client wrote (set by summarize); None = unknown
    bad = qty >= n and (client_nums is None or qty in client_nums or qty == n)
    return {"field": "total_unit", "ok": not bad, "invented": False,
            "detail": f"pack of {n} in the offer name, card quantity {qty}"}


def summarize(rows: list[dict], cv: CatalogView | None, feed=None, records: list[Record] | None = None) -> dict:
    meta = [r for r in rows if r.get("kind") == "meta"]
    meta = meta[-1] if meta else {}
    t1 = [{**r, "outcome": row_outcome(r)} for r in latest(rows, "turn1").values()]
    t2 = {k: {**r, "outcome": row_outcome(r)} for k, r in latest(rows, "turn2").items()}
    unanswered_ids = {d for r in rows if r.get("kind") == "unanswered" for d in r.get("dialog_ids") or []}
    recs = {r.id: r for r in (records if records is not None else load_records())}
    n = len(t1)
    oc = Counter(r["outcome"] for r in t1)
    by_cat: dict[str, Counter] = defaultdict(Counter)
    for r in t1:
        by_cat[r["category"]][r["outcome"]] += 1
    codes = Counter(r["handoff_code"] for r in t1 if r["outcome"] == "handoff")
    paths = Counter(r["path_class"] for r in t1 if r["outcome"] != "error")
    ok = [r for r in t1 if r["outcome"] != "error"]
    cost = [r["cost_rub"] for r in ok]
    names: set[str] = set()

    # facts on the cards, checked by code against the feed (eval/checks.py)
    facts, by_field, wrong = Counter(), Counter(), []
    if feed is not None:
        rec_nums: dict[str, set[int]] = {}
        for rec in records or []:
            rec_nums[str(rec.id)] = {int(x) for x in re.findall(r"\d{1,6}", rec.text or "")}
        for r in t1 + list(t2.values()):
            # the rule-based second turn names the quantity 10
            nums = rec_nums.get(str(r["record"]))
            if nums is not None and r["kind"] != "turn1":
                nums = nums | {10}
            for c in r["cards"]:
                o = feed.get(str(c.get("offer_id")))
                pf = pack_fact({**c, "_client_numbers": nums}, o.name if o else "")
                for f in check_card(c, feed) + ([pf] if pf else []):
                    kind = "invented" if f["invented"] else "correct" if f["ok"] else "wrong"
                    facts["stated"] += 1
                    facts[kind] += 1
                    if kind != "correct":
                        by_field[f["field"]] += 1
                        wrong.append({"record": r["record"], "turn": 1 if r["kind"] == "turn1" else 2,
                                      "offer_id": str(c.get("offer_id")), "field": f["field"], "kind": kind})

    # unmet demand and suspicious outcomes
    no_price, outside, vendor_only, kb_topics, gaps = Counter(), Counter(), Counter(), Counter(), Counter()
    outside_unnamed = 0
    kb_miss, kb_miss_by_cat = 0, Counter()
    flags: dict[str, list[str]] = defaultdict(list)
    outside_info: dict[str, dict] = {}
    titles = kb_titles()
    for r in t1:
        rec = recs.get(r["record"])
        dem = demand_of(rec, r, cv) if (cv is not None and rec is not None) else {}
        card_offers = [cv.offer(str(c.get("offer_id"))) for c in r["cards"]] if cv else []
        card_offers = [o for o in card_offers if o]
        # «Спрашивают, а цены нет»: a no_price hand-off or a card with no price
        if (r["outcome"] == "handoff" and r["handoff_code"] == "no_price") or r["outcome"] == "unpriced_card":
            lid = next((o["line_id"] for o in card_offers if not o["price"]), None) \
                or next((x for x in dem.get("agent_lines") or [] if cv and (cv.line(x) or {}).get("n_priced") == 0),
                        None) \
                or dem.get("page_line") or (dem.get("state_line") if dem.get("state") == "no_price" else None)
            if lid:
                no_price[("line", lid)] += 1
            elif dem.get("url_vendor") or dem.get("state_vendor"):
                no_price[("vendor", dem.get("state_vendor") or cv.slugs.get(dem["url_vendor"]))] += 1
            if r["handoff_code"] == "no_price" and lid and cv:
                ln = cv.line(lid)
                if ln and ln["n_priced"] > 0:
                    flags["no_price_but_line_priced"].append(r["record"])
        # «Спрашивают, а в каталоге нет»: a known product outside the catalog in the prefetch phrase, or the agent said
        # «not in catalog» (a not_in_catalog hand-off or the code answer of that path)
        not_in_cat = r["handoff_code"] == "not_in_catalog" or str(r.get("path") or "") == "fast_not_in_catalog"
        if dem.get("outside"):
            o = dem["outside"]
            outside[o["product"]] += 1
            outside_info[o["product"]] = o
        elif not not_in_cat:
            pass
        elif dem.get("state_vendor"):
            vendor_only[dem["state_vendor"]] += 1
        else:
            outside_unnamed += 1
        # feed gap: the client wrote from a product page of the shop that has no offer in the feed
        if cv and rec is not None and feed_gap(rec.page_url, cv):
            gaps[shop_url(rec.page_url)] += 1
        # knowledge base
        for s in r["sources"]:
            if str(s.get("id", "")).startswith("kb:"):
                kb_topics[s["id"]] += 1
        kb_steps = [s for s in r["steps"] if s.get("tool") == "kb_search"]
        kb_src = any(str(s.get("id", "")).startswith(("kb:", "kbm:")) for s in r["sources"])
        if not kb_src and (r.get("dialog_id") in unanswered_ids
                           or (kb_steps and all(s["result"].startswith("0 ") for s in kb_steps))):
            kb_miss += 1
            kb_miss_by_cat[r["category"]] += 1
        # suspicious outcomes for a human look
        sent = r.get("sent") or ""
        if any((_dec(c.get("total")) or 0) > BIG_TOTAL for c in r["cards"]) and not _has_qty(sent):
            flags["big_total_no_quantity"].append(r["record"])
        uv = dem.get("url_vendor")
        if uv and any(o["vendor_slug"] and o["vendor_slug"] != uv for o in card_offers):
            flags["card_vendor_differs_from_page"].append(r["record"])
        if r["outcome"] == "error":
            flags["error"].append(r["record"])

    def line_rows(counter: Counter, top: int) -> list[dict]:
        out = []
        for (kind, key), cnt in counter.most_common(top):
            if kind == "line" and cv:
                ln = cv.line(key) or {"line_id": key, "name": None, "vendor": None, "url": None, "n_offers": 0}
                names.update(x for x in (ln["name"], ln["vendor"], ln["line_id"]) if x)
                out.append({"line_id": ln["line_id"], "name": ln["name"], "vendor": ln["vendor"], "url": ln["url"],
                            "offers": ln.get("n_offers"), "count": cnt})
            else:
                names.add(str(key))
                out.append({"line_id": None, "name": None, "vendor": key, "url": None, "offers": None, "count": cnt})
        return out

    outside_rows = []
    for prod, cnt in outside.most_common(20):
        o = outside_info[prod]
        names.update(x for x in (prod, o["vendor"], o["class_title"]) if x)
        outside_rows.append({"product": prod, "vendor": o["vendor"], "class_id": o["class_id"],
                             "class_title": o["class_title"], "count": cnt, "kind": "outside"})
    for v, cnt in vendor_only.most_common(max(0, 20 - len(outside_rows))):
        names.add(v)
        outside_rows.append({"product": None, "vendor": v, "class_id": None, "class_title": None, "count": cnt,
                             "kind": "vendor_without_product"})
    kb_rows = []
    for kid, cnt in kb_topics.most_common(15):
        t = titles.get(kid)
        if t:
            names.add(t)
        kb_rows.append({"id": kid, "title": t, "count": cnt})

    # second turn
    fu = None
    if t2:
        oc2 = Counter(r["outcome"] for r in t2.values())
        closed2 = sum(oc2[k] for k in CLOSED)
        fu = {"n": len(t2), "client_text": "rule-based: quantity 10, new licence, 1 year, legal entity",
              "outcomes": {k: oc2.get(k, 0) for k in OUTCOMES if oc2.get(k)}, "closed": closed2,
              "kp": sum(1 for r in t2.values() if r["kp"]),
              "closed_in_two_turns": sum(oc[k] for k in CLOSED) + closed2,
              "closed_in_two_turns_share": round((sum(oc[k] for k in CLOSED) + closed2) / n, 3) if n else None}

    closed1 = sum(oc[k] for k in CLOSED)
    # the generic fallback of the turn cap does not answer: it offers the operator, so it is not «without manager»
    no_person = n - oc["handoff"] - oc["error"] - oc["timeout_fallback"]
    closed_mgr = fu["closed_in_two_turns"] if fu else closed1
    s = {
        "sample": n < TOTAL_RECORDS, "n": n, "total_records": TOTAL_RECORDS,
        "run": {"date": local_date(meta.get("date")), "model": meta.get("model"), "commit": meta.get("commit"),
                "mode": meta.get("mode"), "turns": "first client message only" + (", plus one rule-based turn" if fu else "")},
        "outcomes": {k: oc.get(k, 0) for k in OUTCOMES},
        "share": {k: round(oc.get(k, 0) / n, 3) if n else None for k in OUTCOMES},
        "answered_without_manager": no_person,
        "answered_without_manager_share": round(no_person / n, 3) if n else None,
        "closed_first_turn": closed1, "closed_first_turn_share": round(closed1 / n, 3) if n else None,
        "by_category": {c: {"n": sum(v.values()), **{k: v[k] for k in OUTCOMES if v.get(k)}}
                        for c, v in sorted(by_cat.items(), key=lambda kv: -sum(kv[1].values()))},
        "handoff_reasons": dict(codes.most_common()),
        "time_s": {"first_step_p50": _q([(r["t_first_step_ms"] or 0) / 1000 for r in ok if r["t_first_step_ms"]], .5),
                   "first_step_p90": _q([(r["t_first_step_ms"] or 0) / 1000 for r in ok if r["t_first_step_ms"]], .9),
                   "answer_p50": _q([r["t_answer_ms"] / 1000 for r in ok if r["t_answer_ms"]], .5),
                   "answer_p90": _q([r["t_answer_ms"] / 1000 for r in ok if r["t_answer_ms"]], .9)},
        "paths": dict(paths), "no_model_share": round(paths["no_model"] / len(ok), 3) if ok else None,
        "kp_drafts": sum(1 for r in t1 if r["kp"]),
        "cost_rub": {"total": round(sum(cost), 2), "per_request": round(sum(cost) / len(cost), 4) if cost else None,
                     "calls_per_request": round(sum(r["calls"] for r in ok) / len(ok), 2) if ok else None,
                     "tokens_in_per_request": round(sum(r["tokens_in"] for r in ok) / len(ok)) if ok else None,
                     "tokens_out_per_request": round(sum(r["tokens_out"] for r in ok) / len(ok)) if ok else None},
        "facts": {"checked": feed is not None, "stated": facts["stated"], "correct": facts["correct"],
                  "wrong": facts["wrong"], "invented": facts["invented"], "by_field": dict(by_field), "items": wrong[:50]},
        "flags": {k: v for k, v in sorted(flags.items())},
        "demand": {"no_price": line_rows(no_price, 30), "no_price_requests": sum(no_price.values()),
                   "outside": outside_rows, "outside_requests": sum(outside.values()) + sum(vendor_only.values()),
                   "not_in_catalog_unnamed": outside_unnamed,
                   "feed_gaps": [{"url": u, "count": c} for u, c in gaps.most_common(20) if u],
                   "feed_gap_requests": sum(gaps.values()),
                   "kb_topics": kb_rows, "kb_no_answer": kb_miss, "kb_no_answer_by_category": dict(kb_miss_by_cat)},
        "followup": fu,
        "classes": {"kb_ending_with_question": "question", "turn_cap_fallback": "timeout_fallback",
                    "rule": "eval/replay.py row_outcome (2026-11-27)"},
        "true_success": true_success(t1, recs, cv),
        "manager_time": {
            "inputs": {"minutes_per_request": MINUTES_PER_REQUEST, "first_answer_wait_min": FIRST_ANSWER_WAIT_MIN,
                       "source": "task owner, kick-off 2026-11-26"},
            "closed_without_manager": closed_mgr,
            "manager_minutes_saved": closed_mgr * MINUTES_PER_REQUEST,
            "formula_minutes": "closed_without_manager × minutes_per_request",
            "answered_at_once": no_person,
            "wait_minutes_removed": no_person * FIRST_ANSWER_WAIT_MIN,
            "formula_wait": "answered_at_once × first_answer_wait_min"},
    }
    s["_names"] = sorted(names)
    return s


# ---------------------------------------------------------------- leak check
def _norm(t: str) -> str:
    return " ".join(t.lower().replace("ё", "е").split())


def strings_of(obj: Any, path: str = "") -> Iterable[tuple[str, str]]:
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from strings_of(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from strings_of(v, f"{path}[{i}]")
    elif isinstance(obj, str):
        yield path, obj


def chat_corpus(records: list[Record] | None = None) -> str:
    return "\n".join(_norm(r.text) for r in (records if records is not None else load_records()))


def leak_problems(summary: dict, corpus: str | None, allowed: set[str] | None) -> list[str]:
    """Problems of a summary: a string longer than 80 characters that is not an allowed catalog name (when `allowed`
    is given), or Cyrillic text that repeats a 25-character run of the chat files (when `corpus` is given). Catalog
    names (line titles, vendors, knowledge base titles, class titles) may match a client's words and are skipped."""
    allowed_n = {_norm(a) for a in allowed} if allowed is not None else set()
    out = []
    for path, s in strings_of(summary):
        ns = _norm(s)
        if allowed is not None and len(s) > LONG_STR and ns not in allowed_n:
            out.append(f"{path}: string of {len(s)} characters is not a catalog name")
        if corpus and re.search(r"[а-яА-Я]", s) and ns not in allowed_n and len(ns) >= CHAT_RUN:
            if any(ns[i:i + CHAT_RUN] in corpus for i in range(len(ns) - CHAT_RUN + 1)):
                out.append(f"{path}: repeats text of the chat files")
    return out


def catalog_names(db: str | Path = CATALOG_DB) -> set[str]:
    """Every name the summary may carry: line titles and vendors, knowledge base titles, outside.yaml names."""
    names: set[str] = set(kb_titles().values())
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        # line_id is the catalog's own slug of the line title: a catalog identifier, never client text
        for t, v, lid in con.execute("SELECT title, vendor, line_id FROM lines"):
            names.update(x for x in (t, v, lid) if x)
        con.close()
    except sqlite3.Error:
        pass
    try:
        import yaml  # noqa: PLC0415
        o = yaml.safe_load((ROOT / "app" / "catalog" / "outside.yaml").read_text(encoding="utf-8"))
        names.update(c["title"] for c in o.get("classes", {}).values())
        for p in o.get("products", []):
            names.update(x for x in (p.get("name"), p.get("vendor")) if x)
    except OSError:
        pass
    return names


def add_step_args(rows: list[dict], dialogs_db: str | Path) -> int:
    """Fill the step args of older run rows (written before the args were kept) from the dialog store of that run:
    turn 1 steps of the row's dialog, in order. Returns the number of rows filled."""
    try:
        con = sqlite3.connect(f"file:{dialogs_db}?mode=ro", uri=True)
    except sqlite3.Error as e:
        print(f"dialogs {dialogs_db}: {e}", file=sys.stderr)
        return 0
    filled = 0
    for r in rows:
        if r.get("kind") not in ("turn1", "turn2") or not r.get("dialog_id"):
            continue
        if any(s.get("args") for s in r.get("steps") or []):
            continue
        turn = 1 if r["kind"] == "turn1" else 2
        got = []
        for tool, args in con.execute("SELECT tool, args FROM steps WHERE dialog_id=? AND turn=? ORDER BY id",
                                      (r["dialog_id"], turn)):
            try:
                a = json.loads(args) if args else {}
            except ValueError:
                a = {}
            sa = step_args({"tool": tool, "args": a if isinstance(a, dict) else {}})
            if sa:
                got.append({"tool": tool, "by": a.get("_by") if isinstance(a, dict) else None, "result": "",
                            "args": sa})
        if got:
            r["steps"] = list(r.get("steps") or []) + got
            filled += 1
    con.close()
    return filled


def compare_runs(old_path: str | Path, new_path: str | Path, ids: set[str] | None = None) -> dict:
    """How many records changed outcome class between two run files, per direction (old → new), turn 1."""
    old = {k: row_outcome(v) for k, v in latest(read_run(old_path), "turn1").items()}
    new = {k: row_outcome(v) for k, v in latest(read_run(new_path), "turn1").items()}
    common = sorted(set(old) & set(new) & (ids if ids else set(old) | set(new)))
    moves = Counter((old[k], new[k]) for k in common if old[k] != new[k])
    recs: dict[str, list[str]] = defaultdict(list)
    for k in common:
        if old[k] != new[k]:
            recs[f"{old[k]} -> {new[k]}"].append(k)
    return {"common": len(common), "changed": sum(moves.values()),
            "moves": {f"{a} -> {b}": c for (a, b), c in moves.most_common()},
            "records": {k: v[:30] for k, v in recs.items()},
            "old": dict(Counter(old[k] for k in common)), "new": dict(Counter(new[k] for k in common))}


def print_compare(c: dict) -> None:
    print(f"records in both runs: {c['common']}, changed outcome class: {c['changed']}")
    for k, v in c["moves"].items():
        ids = ", ".join(c["records"].get(k, [])[:12])
        print(f"  {k}: {v}   ({ids}{' …' if v > 12 else ''})")
    print("old: " + ", ".join(f"{k} {v}" for k, v in sorted(c["old"].items(), key=lambda kv: -kv[1])))
    print("new: " + ", ".join(f"{k} {v}" for k, v in sorted(c["new"].items(), key=lambda kv: -kv[1])))


def parse_ids(ids: str | None, ids_file: str | None) -> set[str]:
    out: set[str] = set()
    for chunk in [ids or ""] + ([Path(ids_file).read_text(encoding="utf-8")] if ids_file else []):
        out.update(x for x in re.split(r"[\s,;]+", chunk) if x.strip())
    return out


def write_summary(run: str | Path, out: str | Path, feed_path: str | None, dialogs: str | None = None) -> int:
    rows = read_run(run)
    if dialogs:
        print(f"step args from {dialogs}: {add_step_args(rows, dialogs)} rows")
    if not latest(rows, "turn1"):
        print(f"{run}: no replay rows")
        return 2
    cv = CatalogView() if Path(CATALOG_DB).exists() else None
    if cv is None:
        print(f"warning: {CATALOG_DB} missing, demand tables stay empty", file=sys.stderr)
    feed = None
    if feed_path and Path(feed_path).exists():
        from eval.feed import build_index  # noqa: PLC0415
        feed = build_index(feed_path)
    records = load_records()
    s = summarize(rows, cv, feed, records)
    allowed = set(s.pop("_names")) | catalog_names()
    probs = leak_problems(s, chat_corpus(records), allowed)
    if probs:
        print("summary NOT written, it would carry text that must stay out of git:\n  " + "\n  ".join(probs[:20]))
        return 3
    Path(out).write_text(json.dumps(s, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"wrote {out}: {s['n']} records, sample={s['sample']}, outcomes {s['outcomes']}")
    return 0


def main() -> None:
    from dotenv import load_dotenv  # noqa: PLC0415
    load_dotenv()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base-url", default="http://127.0.0.1:8096")
    ap.add_argument("--out", help="run JSONL (replay, followup) or summary JSON (--summarize)")
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--limit", type=int, help="replay N records spread evenly over the chat files")
    ap.add_argument("--resume", action="store_true", help="continue an existing run file (skip records in it)")
    ap.add_argument("--retry-errors", action="store_true", help="with --resume: run again the records with an error")
    ap.add_argument("--followup", action="store_true", help="one rule-based client turn for clarifying questions")
    ap.add_argument("--summarize", metavar="RUN_JSONL", help="write the summary of a run file to --out")
    ap.add_argument("--feed", default=os.getenv("FEED_PATH", "data/feed.xml"))
    ap.add_argument("--dialogs", help="with --summarize: dialog store of the run, for the tool args of older rows")
    ap.add_argument("--ids", help="only these record ids (comma separated): a partial rerun, or a filter of --compare")
    ap.add_argument("--ids-file", help="record ids in a file (comma, space or new line separated)")
    ap.add_argument("--compare", nargs=2, metavar=("OLD_JSONL", "NEW_JSONL"),
                    help="print how many records changed outcome class, per direction")
    a = ap.parse_args()
    a.ids = parse_ids(a.ids, a.ids_file) or None
    if a.compare:
        print_compare(compare_runs(a.compare[0], a.compare[1], a.ids))
        raise SystemExit(0)
    if a.summarize:
        raise SystemExit(write_summary(a.summarize, a.out or SUMMARY_PATH, a.feed, a.dialogs))
    if not a.out:
        ap.error("--out is required")
    raise SystemExit(asyncio.run(run_replay(a)))


if __name__ == "__main__":
    main()
