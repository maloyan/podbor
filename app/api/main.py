"""FastAPI app: chat over SSE, dialog view, manager endpoints, КП files, static web/."""
from __future__ import annotations

import functools
import json
import logging
import os
import re
import subprocess
import time
from collections import defaultdict, deque
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app.agent.pii import mask_pii
from app.api import kp_customer, manager

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
log = logging.getLogger("podbor.api")
KP_ID_RE = re.compile(r"[0-9a-f]{32}")
NO_KP_ACCESS = "нет доступа"


@functools.lru_cache(maxsize=1)
def _git_commit() -> str | None:
    """`git rev-parse --short HEAD` of the repository next to this file; None when git or the repository is missing."""
    try:
        root = Path(__file__).resolve().parents[2]
        out = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=root, capture_output=True, text=True,
                             timeout=2, check=False)
        return out.stdout.strip() or None if out.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def commit_id() -> str:
    """GIT_COMMIT (written by the deploy), else the local git HEAD, else «unknown»."""
    return os.getenv("GIT_COMMIT") or _git_commit() or "unknown"


class ChatIn(BaseModel):
    dialog_id: str | None = None
    message: str
    page_url: str | None = None
    dialog_key: str | None = None  # secret of the dialog (from the first `step` event or the `done` event)
    contour: str | None = None  # model contour of a NEW dialog: cloud | ru (a later value is ignored)


class FeedbackIn(BaseModel):
    ts: float  # timestamp of the agent message
    helpful: bool
    dialog_key: str | None = None


class BuyClickIn(BaseModel):
    offer_id: str
    dialog_key: str | None = None


NO_CACHE_SUFFIXES =(".html", ".js", ".css")


class NoCacheStaticFiles(StaticFiles):
    """Static web/: pages, scripts and styles get Cache-Control: no-cache, so a browser revalidates them
    (ETag / Last-Modified) after each deploy. Other files keep the default headers."""

    async def get_response(self, path: str, scope):
        resp = await super().get_response(path, scope)
        p = path.rstrip("/")
        if p in ("", ".") or p.endswith(NO_CACHE_SUFFIXES) or "." not in p.rsplit("/", 1)[-1]:
            resp.headers["Cache-Control"] = "no-cache"
        return resp


class RateLimiter:
    """Sliding window per IP: N messages per minute and M per day (env names of the limits, defaults)."""

    def __init__(self, per_min_env: str = "RATE_LIMIT_PER_MIN", per_min: int = 10,
                 per_day_env: str = "RATE_LIMIT_PER_DAY", per_day: int = 300):
        self.hits: dict[str, deque] = defaultdict(deque)
        self.limits = (per_min_env, per_min, per_day_env, per_day)

    def allow(self, ip: str) -> bool:
        min_env, min_def, day_env, day_def = self.limits
        per_min = int(os.getenv(min_env, str(min_def)))
        per_day = int(os.getenv(day_env, str(day_def)))
        now = time.time()
        q = self.hits[ip]
        while q and now - q[0] > 86400:
            q.popleft()
        if len(q) >= per_day or sum(1 for t in q if now - t < 60) >= per_min:
            return False
        q.append(now)
        return True


def client_ip(request: Request) -> str:
    """The real client IP. Proxy headers count only with TRUST_PROXY=1 (they are easy to forge otherwise)."""
    if os.getenv("TRUST_PROXY") == "1":
        cf = request.headers.get("cf-connecting-ip", "").strip()
        if cf:
            return cf
        xff = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
        if xff:
            return xff
    return request.client.host if request.client else "?"


def is_manager(request: Request) -> bool:
    return manager.token_ok(request.headers.get("x-manager-token"))


def key_strict() -> bool:
    """Strict by default: a request for an existing dialog needs its key. DIALOG_KEY_STRICT=0 only for old tests."""
    return os.getenv("DIALOG_KEY_STRICT", "1").strip() != "0"


def sent_key(request: Request, body_key: str | None = None) -> str | None:
    """The dialog key from the body, the query ?key= or the header X-Dialog-Key."""
    return body_key or request.query_params.get("key") or request.headers.get("x-dialog-key") or None


def key_allows(store: Any, dialog_id: str, key: str | None) -> bool:
    """Write routes (chat, operator): a wrong key is refused; a missing key passes unless DIALOG_KEY_STRICT=1."""
    if key:
        return store.check_key(dialog_id, key)
    return not key_strict()


NO_ACCESS = "нет доступа к диалогу"


def _mask_args(args: object) -> object:
    try:
        return json.loads(mask_pii(json.dumps(args, ensure_ascii=False)))
    except (TypeError, ValueError):
        return {}


def approved_kp_links(agent: Any, msgs: list[dict]) -> None:
    """A КП the manager approved: its link in the dialog history gets ?v= of the rebuilt file and the mark
    `kp_approved`, so the client's КП card opens the approved version and says «проверено менеджером»."""
    from app.api import kp_customer  # noqa: PLC0415
    for m in msgs:
        r = m.get("rendered")
        url = (r or {}).get("kp_url") if isinstance(r, dict) else None
        k = re.search(r"/kp/([0-9a-f]{32})\.pdf", url or "")
        kp = agent.store.get_kp(k.group(1)) if k else None
        if kp is None or kp.get("status") != "approved":
            continue
        base = re.sub(r"[?&]v=\d+", "", url)
        m["rendered"] = {**r, "kp_url": f"{base}{'&' if '?' in base else '?'}v={kp_customer.version(agent, kp)}",
                         "kp_approved": True}


def public_status(d: dict) -> str:
    """open | handoff | pending_manager (an assist-mode draft waits for the manager) | closed."""
    if d.get("status") == "closed":
        return "closed"
    if d.get("draft"):
        return "pending_manager"
    return "handoff" if d.get("status") == "handoff" else "open"


def create_app(agent: Any = None, web_dir: str | Path = "web") -> FastAPI:
    app = FastAPI(title="Подбор: агент магазина")
    app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
    state = {"agent": agent}

    def get_agent():
        if state["agent"] is None:
            from app.api.deps import build_agent  # noqa: PLC0415
            state["agent"] = build_agent()
        return state["agent"]

    app.state.get_agent = get_agent
    limiter = RateLimiter()
    kp_limiter = RateLimiter("KP_RATE_LIMIT_PER_MIN", 30, "KP_RATE_LIMIT_PER_DAY", 1000)
    if manager.manager_token() is None:
        log.warning("manager screen is OFF: MANAGER_TOKEN is empty, a default or shorter than %d characters",
                    manager.MIN_TOKEN_LEN)

    @app.get("/healthz")
    def healthz():
        from app.api.deps import WIRING  # noqa: PLC0415
        a = get_agent()
        out = {"ok": True, "model": getattr(a.llm, "model", None), "mode": a.mode, "wiring": WIRING,
               "manager": "on" if manager.manager_token() else "off"}
        contours = getattr(a, "contours", None)
        if contours is not None:  # the model contours the widget may offer (app/agent/llm_contour.py)
            out["contours"] = contours.info()
            out["default_contour"] = contours.default()
        status = getattr(a.llm, "status", None)
        if callable(status):  # app/agent/failover.py: the provider chain and the providers marked down
            out["llm_chain"] = status()
        from app.api import budget, catalog_ops  # noqa: PLC0415  (freshness of the catalog, daily spend cap)
        try:
            out["catalog"] = catalog_ops.public_status()
            out["budget"] = budget.status(a.store)
        except Exception as e:  # noqa: BLE001  the health answer never fails on a status block
            log.warning("healthz status block failed: %s", e)
        return out

    @app.post("/api/chat")
    async def chat(body: ChatIn, request: Request):
        msg = body.message.strip()
        if not msg:
            raise HTTPException(422, "пустое сообщение")
        from app.agent.spec import message_limit  # noqa: PLC0415  (a pasted list may be up to 12,000 characters)
        if len(msg) > message_limit(msg):
            raise HTTPException(413, "сообщение слишком длинное")
        if not limiter.allow(client_ip(request)):
            raise HTTPException(429, "слишком много сообщений, попробуйте через минуту")
        a = get_agent()
        did = body.dialog_id or None
        if did and a.store.get(did) is None:
            did = None  # a client-chosen id is never used as is: the server makes a fresh unguessable id
        if did and not key_allows(a.store, did, sent_key(request, body.dialog_key)):
            raise HTTPException(403, NO_ACCESS)

        from app.api import budget, turn_hooks  # noqa: PLC0415  (review mode, cost, price time, copilot)
        budget.ensure_guard(a)

        asked = body.contour if did is None else None  # the contour is fixed at the first message of a dialog

        async def stream():
            from app.agent.llm_contour import REQ  # noqa: PLC0415
            REQ.set(asked)
            async for ev in turn_hooks.wrap(a, did, a.run_turn(did, msg, body.page_url)):
                yield ev.sse()

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.post("/api/dialogs/{dialog_id}/operator")
    async def operator(dialog_id: str, request: Request):
        """The widget button «Позвать оператора»: the dialog goes to the manager queue at once with the server
        summary (need, slots, offered positions with totals, last question). No model call."""
        if not limiter.allow(client_ip(request)):
            raise HTTPException(429, "слишком много сообщений, попробуйте через минуту")
        a = get_agent()
        if a.store.get(dialog_id) is not None and not is_manager(request) \
                and not key_allows(a.store, dialog_id, sent_key(request)):
            raise HTTPException(403, NO_ACCESS)
        out = await a.call_operator(dialog_id, via="button")
        if out is None:
            raise HTTPException(404, "нет диалога")
        from app.api import copilot  # noqa: PLC0415  (draft reply for the manager, after the hand-off is stored)
        if copilot.eager():
            copilot.schedule(a, dialog_id)
        return {"ok": True, "dialog_id": dialog_id, "status": "handoff", **out}

    def _client_write(dialog_id: str, request: Request, key: str | None):
        if not limiter.allow(client_ip(request)):
            raise HTTPException(429, "слишком много сообщений, попробуйте через минуту")
        st = get_agent().store
        if st.get(dialog_id) is None or not key_allows(st, dialog_id, sent_key(request, key)):
            raise HTTPException(403, NO_ACCESS)
        return st

    @app.post("/api/dialogs/{dialog_id}/feedback")
    def feedback(dialog_id: str, body: FeedbackIn, request: Request):
        """«Ответ помог» / «Не помог» under an agent answer (the answer is named by its timestamp)."""
        from app.api import client_events  # noqa: PLC0415
        st = _client_write(dialog_id, request, body.dialog_key)
        if not client_events.set_feedback(st, dialog_id, body.ts, body.helpful):
            raise HTTPException(404, "нет такого ответа")
        return {"ok": True, "helpful": body.helpful}

    @app.post("/api/dialogs/{dialog_id}/buy-click")
    def buy_click(dialog_id: str, body: BuyClickIn, request: Request):
        """A click on «Купить на Store»: dialog, offer id, time."""
        from app.api import client_events  # noqa: PLC0415
        st = _client_write(dialog_id, request, body.dialog_key)
        client_events.log_buy_click(st, dialog_id, body.offer_id)
        return {"ok": True}

    @app.get("/api/dialogs/{dialog_id}")
    def get_dialog(dialog_id: str, request: Request):
        """Public view: needs the dialog key (?key= or X-Dialog-Key); client messages and tool arguments are masked.
        The manager token needs no key and gets the raw text. A public caller gets 403 for a wrong key and for an
        unknown id alike, so ids cannot be probed."""
        st = get_agent().store
        raw = is_manager(request)
        if not raw and not st.check_key(dialog_id, sent_key(request)):
            raise HTTPException(403, NO_ACCESS)
        from app.api import review  # noqa: PLC0415  (REVIEW_AUTO_SEND_MIN: drafts past the timeout go out now)
        review.auto_send_due(st)
        d = st.get(dialog_id)
        if not d:
            raise HTTPException(404, "нет диалога")
        msgs = [{"ts": m["ts"], "role": m["role"],
                 "content": m["content"] if raw or m["role"] != "user" else (m["masked"] or mask_pii(m["content"])),
                 "rendered": m["meta"].get("rendered")} for m in st.messages(dialog_id)]
        approved_kp_links(get_agent(), msgs)
        steps = st.steps(dialog_id)
        if not raw:
            for s_ in steps:
                s_["args"] = _mask_args(s_["args"])
        public = {k: d.get(k) for k in ("id", "status", "created", "updated", "handoff_code", "confidence")}
        out = {"dialog": public, "status": public_status(d), "messages": msgs, "slots": d["slots"], "steps": steps,
               "masked": not raw, "kp_customer": kp_customer.public_customer(kp_customer.get_customer(st, dialog_id))}
        contours = getattr(get_agent(), "contours", None)
        if contours is not None:
            out["contour"] = contours.dialog_info(st, dialog_id)
        from app.api import client_events  # noqa: PLC0415
        out["feedback"] = [{"ts": t, "helpful": h} for t, h in client_events.feedback_of(st, dialog_id).items()]
        if (d.get("draft") or {}).get("review"):  # an answer waits for the manager: the widget shows the calm state
            out["review"] = {"pending": True, "text": review.pending_text(), "sla_min": review.sla_min()}
        return out

    @app.get("/version")
    def version():
        return {"commit": commit_id(), "built_at": os.getenv("BUILT_AT") or None}

    @app.get("/kp/{name}")
    def kp_file(name: str, request: Request):
        """A КП file: only with the key of the dialog that owns it (?key= or X-Dialog-Key), the signed link token
        (?t=, the server puts it into every link it gives) or the manager token. Anything else: the same 403, so
        a caller cannot learn whether a file exists."""
        if not kp_limiter.allow(client_ip(request)):
            raise HTTPException(429, "слишком много запросов, попробуйте через минуту")
        kp_id = name.removesuffix(".pdf")
        a = get_agent()
        kp = a.store.get_kp(kp_id) if KP_ID_RE.fullmatch(kp_id) else None
        allowed = kp is not None and (
            is_manager(request) or a.store.check_key(kp["dialog_id"], sent_key(request))
            or a.store.check_kp_token(kp_id, request.query_params.get("t")))
        if not allowed or not Path(kp["path"]).exists():
            raise HTTPException(403, NO_KP_ACCESS)
        # the version with the client's requisites when the dialog has them (app/api/kp_customer.py)
        return FileResponse(kp_customer.kp_path(a, kp), media_type="application/pdf", filename=f"KP_{kp_id}.pdf",
                            headers={"Cache-Control": "no-cache"})

    from app.api import catalog_ops, copilot, demo, mgr_tools, review  # noqa: PLC0415  (pilot features)
    app.include_router(demo.router)  # read-only demo of the manager screen, before the manager routes
    app.include_router(review.router)
    app.include_router(copilot.router)
    app.include_router(catalog_ops.router)
    app.include_router(mgr_tools.router)
    catalog_ops.start_scheduler()  # FEED_REFRESH_EVERY_H > 0: the daily feed refresh in this process
    app.include_router(manager.router)
    app.include_router(kp_customer.router)
    from app.api.analytics import router as analytics_router  # noqa: PLC0415  (replay of the 495 requests, docs/REPLAY.md)
    app.include_router(analytics_router)
    from app.webim.adapter import router as webim_router  # noqa: PLC0415  (Webim external bot, docs/WEBIM.md)
    app.include_router(webim_router)
    from app.api.proof import router as proof_router  # noqa: PLC0415  (/proof: scripted-model checks, docs/GUARDS.md)
    app.include_router(proof_router)
    from app.api.materials import router as materials_router  # noqa: PLC0415  (/materials: page for the jury)
    app.include_router(materials_router)
    web = Path(web_dir)
    web.mkdir(parents=True, exist_ok=True)
    app.mount("/", NoCacheStaticFiles(directory=str(web), html=True), name="web")
    return app


app = create_app()
