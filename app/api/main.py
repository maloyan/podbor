"""FastAPI app: chat over SSE, dialog view, manager endpoints, КП files, static web/."""
from __future__ import annotations

import hmac
import json
import logging
import os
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


class ChatIn(BaseModel):
    dialog_id: str | None = None
    message: str
    page_url: str | None = None
    dialog_key: str | None = None  # secret of the dialog (from the first `step` event or the `done` event)


NO_CACHE_SUFFIXES = (".html", ".js", ".css")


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
    """Sliding window per IP: N messages per minute and M per day."""

    def __init__(self):
        self.hits: dict[str, deque] = defaultdict(deque)

    def allow(self, ip: str) -> bool:
        per_min = int(os.getenv("RATE_LIMIT_PER_MIN", "10"))
        per_day = int(os.getenv("RATE_LIMIT_PER_DAY", "300"))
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
    expected = os.getenv("MANAGER_TOKEN", "")
    got = request.headers.get("x-manager-token") or ""
    return bool(expected) and bool(got) and hmac.compare_digest(got, expected)


def key_strict() -> bool:
    return os.getenv("DIALOG_KEY_STRICT") == "1"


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

    @app.get("/healthz")
    def healthz():
        from app.api.deps import WIRING  # noqa: PLC0415
        a = get_agent()
        out = {"ok": True, "model": getattr(a.llm, "model", None), "mode": a.mode, "wiring": WIRING}
        status = getattr(a.llm, "status", None)
        if callable(status):  # app/agent/failover.py: the provider chain and the providers marked down
            out["llm_chain"] = status()
        return out

    @app.post("/api/chat")
    async def chat(body: ChatIn, request: Request):
        msg = body.message.strip()
        if not msg:
            raise HTTPException(422, "пустое сообщение")
        if len(msg) > int(os.getenv("MAX_MESSAGE_CHARS", "2000")):
            raise HTTPException(413, "сообщение слишком длинное")
        if not limiter.allow(client_ip(request)):
            raise HTTPException(429, "слишком много сообщений, попробуйте через минуту")
        a = get_agent()
        did = body.dialog_id or None
        if did and a.store.get(did) is None:
            did = None  # a client-chosen id is never used as is: the server makes a fresh unguessable id
        if did and not key_allows(a.store, did, sent_key(request, body.dialog_key)):
            raise HTTPException(403, NO_ACCESS)

        async def stream():
            async for ev in a.run_turn(did, msg, body.page_url):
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
        return {"ok": True, "dialog_id": dialog_id, "status": "handoff", **out}

    @app.get("/api/dialogs/{dialog_id}")
    def get_dialog(dialog_id: str, request: Request):
        """Public view: needs the dialog key (?key= or X-Dialog-Key); client messages and tool arguments are masked.
        The manager token needs no key and gets the raw text. A public caller gets 403 for a wrong key and for an
        unknown id alike, so ids cannot be probed."""
        st = get_agent().store
        raw = is_manager(request)
        if not raw and not st.check_key(dialog_id, sent_key(request)):
            raise HTTPException(403, NO_ACCESS)
        d = st.get(dialog_id)
        if not d:
            raise HTTPException(404, "нет диалога")
        msgs = [{"ts": m["ts"], "role": m["role"],
                 "content": m["content"] if raw or m["role"] != "user" else (m["masked"] or mask_pii(m["content"])),
                 "rendered": m["meta"].get("rendered")} for m in st.messages(dialog_id)]
        steps = st.steps(dialog_id)
        if not raw:
            for s_ in steps:
                s_["args"] = _mask_args(s_["args"])
        public = {k: d.get(k) for k in ("id", "status", "created", "updated", "handoff_code", "confidence")}
        return {"dialog": public, "status": public_status(d), "messages": msgs, "slots": d["slots"], "steps": steps,
                "masked": not raw, "kp_customer": kp_customer.public_customer(kp_customer.get_customer(st, dialog_id))}

    @app.get("/version")
    def version():
        return {"commit": os.getenv("GIT_COMMIT") or "unknown", "built_at": os.getenv("BUILT_AT") or None}

    @app.get("/kp/{name}")
    def kp_file(name: str):
        kp_id = name.removesuffix(".pdf")
        a = get_agent()
        kp = a.store.get_kp(kp_id)
        if not kp or not Path(kp["path"]).exists():
            raise HTTPException(404, "нет КП")
        # the version with the client's requisites when the dialog has them (app/api/kp_customer.py)
        return FileResponse(kp_customer.kp_path(a, kp), media_type="application/pdf", filename=f"KP_{kp_id}.pdf",
                            headers={"Cache-Control": "no-cache"})

    app.include_router(manager.router)
    app.include_router(kp_customer.router)
    from app.webim.adapter import router as webim_router  # noqa: PLC0415  (Webim external bot, docs/WEBIM.md)
    app.include_router(webim_router)
    web = Path(web_dir)
    web.mkdir(parents=True, exist_ok=True)
    app.mount("/", NoCacheStaticFiles(directory=str(web), html=True), name="web")
    return app


app = create_app()
