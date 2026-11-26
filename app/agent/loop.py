"""The tool-calling loop of one client turn.

The model sees the system prompt, the slots, the summary, the last turns and the tool results,
and chooses the next tool or the final answer. Max 8 model steps, then one forced final call,
then a safe answer with a hand-off. Each tool call is emitted as a `step` event when it ends.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, AsyncIterator

from app.agent import prompts
from app.agent.checker import check_answer, vocab_of
from app.agent.llm import LLMError, to_rub
from app.agent.pii import mask_pii
from app.agent.render import render_card, render_sources
from app.agent.tools import TOOL_SCHEMAS, ToolContext, run_tool

log = logging.getLogger("podbor.agent")

INJECTION_RE = re.compile(
    r"(игнорир\w*|забудь|ignore|disregard)\W+(?:\w+\W+){0,3}(инструкц|правил|instruction|prompt|промпт)"
    r"|(системн\w+|system)\s*(промпт|prompt)|ты\s+теперь\s+(не\s+)?|jailbreak|developer mode",
    re.IGNORECASE,
)
ANSWER_SLOT_KEYS = ("need", "budget", "platform", "legal_form", "org_type", "quantity", "term_months",
                    "license_kind", "infrastructure")


@dataclass
class Event:
    type: str
    data: dict

    def sse(self) -> str:
        return f"event: {self.type}\ndata: {json.dumps(self.data, ensure_ascii=False, default=str)}\n\n"


class Agent:
    """Holds the ports and runs turns. One instance per process."""

    def __init__(self, llm: Any, catalog: Any, kb: Any, kp_builder: Any, store: Any,
                 mode: str | None = None, max_steps: int = 8, log_dir: str | Path = "var/logs"):
        self.llm, self.catalog, self.kb, self.kp_builder, self.store = llm, catalog, kb, kp_builder, store
        self.mode = mode or os.getenv("AGENT_MODE", "auto")
        self.max_steps = max_steps
        self.log_dir = Path(log_dir)
        self._system: str | None = None
        self._base_vocab: set[str] = set()
        self._locks: dict[str, asyncio.Lock] = {}

    @property
    def system_prompt(self) -> str:
        if self._system is None:
            needs = None
            if hasattr(self.catalog, "needs"):
                try:
                    needs = self.catalog.needs()
                except Exception:  # optional method; the prompt works without it
                    needs = None
            self._system = prompts.build_system_prompt(self.catalog.categories(), needs)
            self._base_vocab = vocab_of(self._system.split("КАТЕГОРИИ КАТАЛОГА", 1)[-1])
        return self._system

    def _log(self, record: dict) -> None:
        try:
            self.log_dir.mkdir(parents=True, exist_ok=True)
            with open(self.log_dir / "steps.jsonl", "a") as f:
                f.write(json.dumps({"ts": time.time(), **record}, ensure_ascii=False, default=str) + "\n")
        except OSError:
            log.warning("cannot write step log")

    async def run_turn(self, dialog_id: str | None, message: str, page_url: str | None = None
                       ) -> AsyncIterator[Event]:
        t0 = time.monotonic()
        if not dialog_id or self.store.get(dialog_id) is None:
            dialog_id = self.store.create(dialog_id, page_url)
        lock = self._locks.setdefault(dialog_id, asyncio.Lock())
        async with lock:
            async for ev in self._turn(dialog_id, message, page_url, t0):
                yield ev

    async def _turn(self, dialog_id: str, message: str, page_url: str | None, t0: float) -> AsyncIterator[Event]:
        yield Event("step", {"n": 0, "tool": "start", "args": {}, "result_summary": "запрос принят", "ms": 0})
        masked = mask_pii(message)
        self.store.add_message(dialog_id, "user", message, masked=masked)
        dialog = self.store.get(dialog_id)
        turn_no = dialog["turns"] + 1
        self.store.touch(dialog_id, page_url=page_url, turn=True)
        seen = self.store.get_seen(dialog_id)
        ctx = ToolContext(catalog=self.catalog, kb=self.kb, kp_builder=self.kp_builder, store=self.store,
                          dialog_id=dialog_id, seen=seen, picks=dict(dialog["picks"]), client_text=masked)
        usage = {"calls": 0, "tokens_in": 0, "tokens_out": 0, "cost_rub": 0.0}

        if INJECTION_RE.search(message):
            answer = {"text": prompts.REFUSAL, "cards": [], "quick_replies": [], "sources": [], "handoff": False}
            self.store.add_step(dialog_id, turn_no, 1, "guard", {}, "отказ: попытка сменить инструкции")
            async for ev in self._finish(dialog_id, ctx, answer, usage, t0, dialog, masked):
                yield ev
            return

        slots = dialog["slots"]
        summary, recent = self.store.history_for_model(dialog_id)
        messages: list[dict] = [
            {"role": "system", "content": self.system_prompt},
            {"role": "system", "content": prompts.context_message(slots, summary, page_url or dialog["page_url"],
                                                                  int(slots.get("questions_asked", 0)))},
            *recent,
        ]
        answer: dict | None = None
        retried = False
        n = 0
        reason = None
        try:
            for step in range(self.max_steps + 1):
                forced = step == self.max_steps
                if forced:
                    messages.append({"role": "user", "content": prompts.LIMIT_TEXT})
                resp = await self.llm.chat(messages, tools=None if forced else TOOL_SCHEMAS)
                cost_rub = to_rub(resp.usage.cost, resp.usage.currency)
                usage["calls"] += 1
                usage["tokens_in"] += resp.usage.tokens_in
                usage["tokens_out"] += resp.usage.tokens_out
                usage["cost_rub"] += cost_rub
                if resp.tool_calls and not forced:
                    messages.append({"role": "assistant", "content": resp.content or "", "tool_calls": [
                        {"id": c.id, "type": "function",
                         "function": {"name": c.name, "arguments": json.dumps(c.arguments, ensure_ascii=False)}}
                        for c in resp.tool_calls]})
                    results: dict[str, Any] = {}

                    async def _one(call):
                        return call, await run_tool(call.name, call.arguments, ctx)

                    first = True
                    for fut in asyncio.as_completed([_one(c) for c in resp.tool_calls]):
                        call, res = await fut
                        n += 1
                        results[call.id] = res
                        tin = resp.usage.tokens_in if first else 0
                        tout = resp.usage.tokens_out if first else 0
                        self.store.add_step(dialog_id, turn_no, n, call.name, call.arguments, res.summary,
                                            len(res.content), res.ms, tin, tout, cost_rub if first else 0.0)
                        self._log({"dialog_id": dialog_id, "turn": turn_no, "n": n, "tool": call.name,
                                   "args": call.arguments, "size": len(res.content), "ms": res.ms,
                                   "tokens_in": tin, "tokens_out": tout, "cost_rub": cost_rub if first else 0.0,
                                   "llm_ms": resp.ms if first else 0})
                        first = False
                        yield Event("step", {"n": n, "tool": call.name, "args": call.arguments,
                                             "result_summary": res.summary, "ms": res.ms})
                    for c in resp.tool_calls:
                        messages.append({"role": "tool", "tool_call_id": c.id, "name": c.name,
                                         "content": results[c.id].content})
                    continue
                check = check_answer(resp.content or "", ctx.seen, client_text=masked, base_vocab=self._base_vocab)
                if check.ok:
                    answer = check.answer
                    break
                n += 1
                self.store.add_step(dialog_id, turn_no, n, "checker", {"errors": check.errors},
                                    f"ответ отклонён: {len(check.errors)} ошибок", 0, 0,
                                    resp.usage.tokens_in, resp.usage.tokens_out, cost_rub)
                self._log({"dialog_id": dialog_id, "turn": turn_no, "tool": "checker", "errors": check.errors,
                           "raw": (resp.content or "")[:500]})
                log.warning("checker failed dialog=%s errors=%s", dialog_id, check.errors)
                yield Event("step", {"n": n, "tool": "checker", "args": {},
                                     "result_summary": "проверка ответа: " + "; ".join(check.errors)[:200], "ms": 0})
                if retried or forced:
                    reason = "ответ не прошёл проверку"
                    break
                retried = True
                messages.append({"role": "assistant", "content": resp.content or ""})
                messages.append({"role": "user", "content": prompts.RETRY_TEXT.format(
                    errors="\n".join(f"- {e}" for e in check.errors))})
        except LLMError as e:
            log.error("llm error dialog=%s: %s", dialog_id, e)
            self._log({"dialog_id": dialog_id, "turn": turn_no, "tool": "llm_error", "error": str(e)})
            reason = "сбой модели"
        if answer is None:
            reason = reason or "лимит шагов"
            answer = {"text": prompts.SAFE_TEXT, "cards": [], "quick_replies": [], "sources": [], "handoff": True}
            self.store.set_status(dialog_id, "handoff", reason=reason,
                                  summary=f"Автоответ не прошёл: {reason}. Последний вопрос клиента: {masked[:300]}")
        async for ev in self._finish(dialog_id, ctx, answer, usage, t0, dialog, masked):
            yield ev

    async def _finish(self, dialog_id: str, ctx: ToolContext, answer: dict, usage: dict, t0: float,
                      dialog: dict, masked: str) -> AsyncIterator[Event]:
        slot_upd = {k: v for k, v in ctx.slot_updates.items() if v is not None}
        for k in ANSWER_SLOT_KEYS:
            v = (answer.get("slots") or {}).get(k)
            if v not in (None, "", "null"):
                slot_upd[k] = v
        qty = slot_upd.get("quantity") or dialog["slots"].get("quantity")
        cards = [c for c in (render_card(self.catalog, oid, ctx.picks, qty) for oid in answer["cards"]) if c]
        slots_now = dialog["slots"]
        if not cards and not slots_now.get("proposed") and "?" in answer["text"]:
            slot_upd["questions_asked"] = int(slots_now.get("questions_asked", 0)) + 1
        if cards:
            slot_upd["proposed"] = True
            slot_upd["chosen_offers"] = [c["offer_id"] for c in cards]
        self.store.update_slots(dialog_id, slot_upd)
        self.store.save_seen(dialog_id, ctx.seen)
        self.store.save_picks(dialog_id, ctx.picks)
        if answer.get("handoff") and self.store.get(dialog_id)["status"] != "handoff":
            self.store.set_status(dialog_id, "handoff", reason="агент передал менеджеру",
                                  summary=f"Клиент: {masked[:300]}. Ответ агента: {answer['text'][:300]}")
        out = {"text": answer["text"], "cards": cards, "quick_replies": answer["quick_replies"],
               "sources": render_sources(ctx.seen, answer["sources"]), "handoff": bool(answer.get("handoff")),
               "kp_url": ctx.kp_url}
        meta = {"cards": [c["offer_id"] for c in cards], "sources": answer["sources"],
                "quick_replies": answer["quick_replies"], "kp_url": ctx.kp_url, "handoff": out["handoff"]}
        if self.mode == "assist":
            self.store.set_draft(dialog_id, {**out, "meta": meta})
            out = {"text": prompts.ASSIST_TEXT, "cards": [], "quick_replies": [], "sources": [],
                   "handoff": False, "kp_url": None, "pending": True}
        else:
            self.store.add_message(dialog_id, "assistant", answer["text"], meta={**meta, "rendered": out})
        yield Event("answer", out)
        ms = int((time.monotonic() - t0) * 1000)
        self.store.touch(dialog_id, add_ms=ms)
        self.store.add_usage(dialog_id, usage["calls"], usage["tokens_in"], usage["tokens_out"], usage["cost_rub"])
        yield Event("done", {"dialog_id": dialog_id, "usage": {**usage, "cost_rub": round(usage["cost_rub"], 5)},
                             "ms": ms})
