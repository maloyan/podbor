"""HTTP client of the product API: POST /api/chat (SSE), GET /api/dialogs/{id}, the КП file, the manager view."""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import httpx


class ApiClient:
    def __init__(self, base_url: str, manager_token: str | None = None, timeout: float = 120.0,
                 max_429_wait: float = 180.0, transport: httpx.AsyncBaseTransport | None = None):
        self.base = base_url.rstrip("/")
        self.token = manager_token
        self.http = httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=10.0), transport=transport)
        self.max_429_wait = max_429_wait
        self.waits_429 = 0
        self.keys: dict[str, str] = {}  # dialog id -> dialog key (from the stream), for the public dialog view

    async def close(self) -> None:
        await self.http.aclose()

    async def healthz(self) -> dict | None:
        try:
            r = await self.http.get(f"{self.base}/healthz", timeout=10)
            return r.json() if r.status_code == 200 else None
        except Exception:
            return None

    async def turn(self, dialog_id: str | None, message: str, page_url: str | None) -> dict:
        """One client turn. Returns {events, answer, done, steps, dialog_id, t_first_ms, t_answer_ms, t_total_ms, status, error}."""
        body = {"dialog_id": dialog_id, "message": message, "page_url": page_url}
        if dialog_id and dialog_id in self.keys:
            body["dialog_key"] = self.keys[dialog_id]
        waited = 0.0
        while True:
            t0 = time.monotonic()
            out: dict[str, Any] = {"events": [], "answer": None, "done": None, "steps": [], "dialog_id": dialog_id,
                                   "t_first_ms": None, "t_first_work_ms": None, "t_answer_ms": None, "t_total_ms": None, "status": None,
                                   "error": None}
            try:
                async with self.http.stream("POST", f"{self.base}/api/chat", json=body,
                                            headers={"Accept": "text/event-stream"}) as r:
                    out["status"] = r.status_code
                    if r.status_code == 429 and waited < self.max_429_wait:
                        self.waits_429 += 1
                        await asyncio.sleep(10)
                        waited += 10
                        continue
                    if r.status_code != 200:
                        txt = (await r.aread()).decode("utf-8", "replace")[:300]
                        out["error"] = f"HTTP {r.status_code}: {txt}"
                        return out
                    ev_type, data_lines = None, []
                    async for line in r.aiter_lines():
                        if line.startswith("event:"):
                            ev_type = line[6:].strip()
                        elif line.startswith("data:"):
                            data_lines.append(line[5:].strip())
                        elif line == "" and ev_type:
                            self._event(out, ev_type, "\n".join(data_lines), t0)
                            ev_type, data_lines = None, []
                    if ev_type:
                        self._event(out, ev_type, "\n".join(data_lines), t0)
            except Exception as e:  # network or protocol error: recorded, the case fails on `transport`
                out["error"] = f"{type(e).__name__}: {e}"
            out["t_total_ms"] = int((time.monotonic() - t0) * 1000)
            if out.get("dialog_key") and out["dialog_id"]:
                self.keys[out["dialog_id"]] = out["dialog_key"]
            if out["answer"] is None and not out["error"]:
                out["error"] = "stream ended with no answer event"
            return out

    @staticmethod
    def _event(out: dict, ev_type: str, data: str, t0: float) -> None:
        ms = int((time.monotonic() - t0) * 1000)
        if out["t_first_ms"] is None:
            out["t_first_ms"] = ms
        if out.get("t_first_work_ms") is None and not (ev_type == "step" and '"tool": "start"' in data):
            out["t_first_work_ms"] = ms  # first event after the immediate «start» step: a tool step or the answer
        try:
            payload = json.loads(data) if data else {}
        except json.JSONDecodeError:
            payload = {"raw": data[:300]}
        out["events"].append({"type": ev_type, "ms": ms})
        if isinstance(payload, dict) and payload.get("dialog_key"):
            out["dialog_key"] = payload["dialog_key"]
        if ev_type == "step":
            out["steps"].append(payload)
        elif ev_type == "answer":
            out["answer"] = payload
            out["t_answer_ms"] = ms
        elif ev_type == "done":
            out["done"] = payload
            out["dialog_id"] = payload.get("dialog_id") or out["dialog_id"]
        elif ev_type == "error":
            out["error"] = f"error event: {payload}"

    async def dialog(self, dialog_id: str) -> dict | None:
        try:
            key = self.keys.get(dialog_id)
            r = await self.http.get(f"{self.base}/api/dialogs/{dialog_id}", params={"key": key} if key else None,
                                    headers={"X-Manager-Token": self.token} if self.token and not key else None,
                                    timeout=20)
            return r.json() if r.status_code == 200 else None
        except Exception:
            return None

    async def manager_dialog(self, dialog_id: str) -> dict | None:
        if not self.token:
            return None
        try:
            r = await self.http.get(f"{self.base}/api/manager/dialogs/{dialog_id}",
                                    headers={"X-Manager-Token": self.token}, timeout=20)
            return r.json() if r.status_code == 200 else None
        except Exception:
            return None

    async def fetch(self, path_or_url: str) -> tuple[int, bytes]:
        url = path_or_url if path_or_url.startswith("http") else f"{self.base}{path_or_url}"
        try:
            r = await self.http.get(url, timeout=30)
            return r.status_code, r.content
        except Exception as e:
            return 0, str(e).encode()
