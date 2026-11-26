"""FastAPI app: chat over SSE, dialog view, manager endpoints, КП files, static web/."""
from __future__ import annotations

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

from app.api import manager

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))


class ChatIn(BaseModel):
    dialog_id: str | None = None
    message: str
    page_url: str | None = None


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
        return {"ok": True, "model": getattr(a.llm, "model", None), "mode": a.mode, "wiring": WIRING}

    @app.post("/api/chat")
    async def chat(body: ChatIn, request: Request):
        msg = body.message.strip()
        if not msg:
            raise HTTPException(422, "пустое сообщение")
        if len(msg) > int(os.getenv("MAX_MESSAGE_CHARS", "2000")):
            raise HTTPException(413, "сообщение слишком длинное")
        ip = request.headers.get("x-forwarded-for", "").split(",")[0].strip() or (
            request.client.host if request.client else "?")
        if not limiter.allow(ip):
            raise HTTPException(429, "слишком много сообщений, попробуйте через минуту")
        a = get_agent()

        async def stream():
            async for ev in a.run_turn(body.dialog_id, msg, body.page_url):
                yield ev.sse()

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.get("/api/dialogs/{dialog_id}")
    def get_dialog(dialog_id: str):
        st = get_agent().store
        d = st.get(dialog_id)
        if not d:
            raise HTTPException(404, "нет диалога")
        msgs = [{"ts": m["ts"], "role": m["role"], "content": m["content"],
                 "rendered": m["meta"].get("rendered")} for m in st.messages(dialog_id)]
        public = {k: d[k] for k in ("id", "status", "created", "updated")}
        return {"dialog": public, "messages": msgs, "slots": d["slots"], "steps": st.steps(dialog_id)}

    @app.get("/kp/{name}")
    def kp_file(name: str):
        kp_id = name.removesuffix(".pdf")
        kp = get_agent().store.get_kp(kp_id)
        if not kp or not Path(kp["path"]).exists():
            raise HTTPException(404, "нет КП")
        return FileResponse(kp["path"], media_type="application/pdf", filename=f"KP_{kp_id}.pdf")

    app.include_router(manager.router)
    web = Path(web_dir)
    web.mkdir(parents=True, exist_ok=True)
    app.mount("/", StaticFiles(directory=str(web), html=True), name="web")
    return app


app = create_app()
