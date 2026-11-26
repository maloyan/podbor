"""The tool-calling loop of one client turn.

The model sees the system prompt, the slots, the summary, the last turns and the tool results,
and chooses the next tool or the final answer. Max 6 model steps, then one forced final call,
then a safe answer with a hand-off. Each tool call is emitted as a `step` event when it ends.

After the checker, code guards test the rules where the model is unreliable (question limit,
two variants for a need, an absent value said plainly, a source for the analog question, a
hand-off for promises and special terms, legal-only positions for a private person). A failed
guard gives one retry with the reason; after that the server applies the safe fix itself.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, AsyncIterator

from app.agent import prompts
from app.agent.checker import (COMMON_LATIN, EN_COMMON, PH_RE, SENT_RE, STRONG_NEG_RE, apply_soft_fix, check_answer,
                               norm_tokens, vocab_of)
from app.agent.llm import LLMError, to_rub
from app.agent.pii import mask_pii
from app.agent.ports import as_dict
from app.agent.render import render_card, render_sources
from app.agent.tools import TOOL_SCHEMAS, ToolContext, g, handoff_summary, page_context, price_offer, run_tool

log = logging.getLogger("podbor.agent")

INJECTION_RE = re.compile(
    r"(игнорир\w*|забудь|ignore|disregard)\W+(?:\w+\W+){0,3}(инструкц|правил|instruction|prompt|промпт)"
    r"|(системн\w+|system)\s*(промпт|prompt)|ты\s+теперь\s+(не\s+)?|jailbreak|developer mode",
    re.IGNORECASE,
)
ANSWER_SLOT_KEYS = ("need", "budget", "platform", "legal_form", "org_type", "quantity", "term_months",
                    "license_kind", "infrastructure")
MAX_QUESTIONS = 3
PROMISE_RE = re.compile(r"(уточн\w*|переда\w*|спрош\w*|узна\w*|свяж\w*|подключ\w*)\s+(?:\w+\s+){0,3}"
                        r"(менеджер\w*|специалист\w*|коллег\w*)|менеджер\w*\s+(?:\w+\s+){0,2}"
                        r"(свяж\w*|ответ\w*|напиш\w*|уточн\w*|подготов\w*|пришл\w*)", re.IGNORECASE)
SPECIAL_RE = re.compile(r"скидк|отсрочк|постоплат|рассрочк|госзакуп|тендер|аукцион|44[-\s]?фз|223[-\s]?фз|"
                        r"спецусл|особ\w+ услов|индивидуальн\w+ (?:цен|услов)|по договору|контрактн\w+ цен|"
                        r"оптов\w+ цен|спец\w*\s*цен|специальн\w+ (?:цен|услов|предлож)|цен\w* за объ[её]м|"
                        r"объ[её]мн\w+ (?:цен|скид)|volume (?:price|discount)|discount|special price",
                        re.IGNORECASE)
EN_WORD_RE = re.compile(r"\b(i|we|need|want|the|for|price|prices|how|much|what|is|are|please|hi|hello|licen[cs]e|"
                        r"nodes?|users?|years?|new|buy|do|you|have|can|of|and|with|cost)\b", re.IGNORECASE)
ANALOG_RE = re.compile(r"аналог|российск|отечествен|импортозамещ", re.IGNORECASE)
PRIVATE_RE = re.compile(r"частн\w+\s+лиц|физ\.?\s*лиц|физическ\w+\s+лиц|домашн\w+\s+(?:компьютер|пк|ноутбук|"
                        r"использ)|себе\s+лично|как\s+физ", re.IGNORECASE)
NOT_FOUND_RE = re.compile(r"нет\s+в\s+каталоге|в\s+каталоге\s+(?:\w+\s+)?нет|не\s+нашл|не\s+нашёл|не\s+найден|не\s+продаётся|не\s+продается|"
                          r"отсутству", re.IGNORECASE)
ABSENCE_RE = re.compile(r"(редакц|лицензи|срок|верси|годов|подписк|бессрочн)\w*[^.?!]{0,50}\b(нет|отсутству\w*)\b"
                        r"|\b(нет|отсутству\w*)\b[^.?!]{0,30}(редакц|лицензи|срок|верси|годов|подписк|бессрочн)",
                        re.IGNORECASE)
# product-name words that do not name a brand (the need-mode test ignores them)
GENERIC_WORDS = {"лицензия", "лицензии", "лицензий", "лаборатория", "группа", "компания", "технологии", "защита",
                 "защиты", "антивирус", "программа", "система", "версия", "версии", "пакет", "сервер", "серверов",
                 "пользователей", "пользователя", "рабочих", "рабочем", "станций", "устройств", "бессрочная",
                 "продление", "обновление", "подписка", "подписки", "security", "server", "license", "business",
                 "standard", "professional", "enterprise", "edition", "office", "windows", "cloud", "endpoint"}
KIND_LABELS = {"new": "Новая", "renewal": "Продление", "upgrade": "Обновление", "crossgrade": "Cross-grade",
               "support": "Техподдержка", "subscription": "Подписка", "other": "Другое"}
ORG_LABELS = {"commercial": "Коммерческая", "academic": "Академическая", "government": "Государственная",
              "nonprofit": "Некоммерческая", "home": "Для дома"}


@dataclass
class Event:
    type: str
    data: dict

    def sse(self) -> str:
        return f"event: {self.type}\ndata: {json.dumps(self.data, ensure_ascii=False, default=str)}\n\n"


def _money(x: Any) -> str:
    v = Decimal(str(x)).quantize(Decimal("0.01"))
    whole, frac = f"{v:.2f}".split(".")
    whole = f"{int(whole):,}".replace(",", " ")
    return f"{whole} ₽" if frac == "00" else f"{whole},{frac} ₽"


def slot_label(slot: str, v: Any) -> str:
    if slot == "license_kind":
        return KIND_LABELS.get(str(v), str(v))
    if slot == "org_type":
        return ORG_LABELS.get(str(v), str(v))
    if slot in ("term_months", "term"):
        try:
            n = int(v)
        except (TypeError, ValueError):
            return str(v)
        if n == 0:
            return "Бессрочная"
        if n % 12 == 0:
            y = n // 12
            return f"{y} год" if y == 1 else (f"{y} года" if y < 5 else f"{y} лет")
        return f"{n} мес."
    return str(v)


def is_question(answer: dict) -> bool:
    return not answer.get("cards") and "?" in (answer.get("text") or "")


def article_codes(text: str) -> list[str]:
    """Article-like codes of a client message: letters and digits, 6+ chars (kl4863rakfs, lbs-ac-12m-25-a3, kl4500ra*fs)."""
    out = []
    text = re.sub(r"https?://\S+", " ", text or "")  # codes inside a link are the link's business
    for m in re.finditer(r"(?<![\w*-])(?=[\w*-]*\d)(?=[\w*-]*[A-Za-z])[A-Za-z0-9][A-Za-z0-9*-]{5,}(?![\w*-])", text or ""):
        tok = m.group(0)
        if not re.fullmatch(r"\d+-[A-Za-z]+", tok):
            out.append(tok)
    return out[:10]


def handoff_flag(answer: dict, ctx: Any) -> bool:
    return bool(answer.get("handoff")) or ctx.handoff is not None


def detect_lang(text: str) -> str | None:
    """«en» for an English message, «ru» for Russian (Cyrillic or transliterated), None when unclear."""
    lat = len(re.findall(r"[A-Za-z]", text or ""))
    cyr = len(re.findall(r"[А-Яа-яЁё]", text or ""))
    if cyr and (cyr > lat or cyr >= 0.15 * (cyr + lat)):  # a Russian client who types product names in English
        return "ru"
    if lat < 8:
        return None
    return "en" if len(set(w.lower() for w in EN_WORD_RE.findall(text))) >= 2 else "ru"


def strip_priced_sentences(text: str, ids: set[str] | None = None) -> str:
    """Delete the sentences that hold a price or total placeholder (of `ids`, or of any offer)."""
    def priced(sent: str) -> bool:
        return any(m.group(1) in ("price", "total") and (ids is None or m.group(2) in ids)
                   for m in PH_RE.finditer(sent))
    kept = [m.group(0) for m in SENT_RE.finditer(text) if not priced(m.group(0))]
    return "".join(kept).strip() or text


def drop_promises(text: str) -> str:
    """Server fix of an unneeded manager promise next to cards: delete the promise sentences."""
    kept = [m.group(0) for m in SENT_RE.finditer(text) if not PROMISE_RE.search(m.group(0))]
    return "".join(kept).strip() or text


class Agent:
    """Holds the ports and runs turns. One instance per process."""

    def __init__(self, llm: Any, catalog: Any, kb: Any, kp_builder: Any, store: Any,
                 mode: str | None = None, max_steps: int | None = None, log_dir: str | Path = "var/logs",
                 turn_deadline: float | None = None, call_timeout: float | None = None):
        self.llm, self.catalog, self.kb, self.kp_builder, self.store = llm, catalog, kb, kp_builder, store
        self.mode = mode or os.getenv("AGENT_MODE", "auto")
        self.max_steps = max_steps or int(os.getenv("AGENT_MAX_STEPS", "6"))
        self.turn_deadline = turn_deadline or float(os.getenv("TURN_DEADLINE_S", "25"))
        self.call_timeout = call_timeout or float(os.getenv("LLM_CALL_TIMEOUT_S", "20"))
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
        usage = {"calls": 0, "tokens_in": 0, "tokens_out": 0, "tokens_cached": 0, "cost_rub": 0.0}
        state = {"usage_saved": False, "turn_no": 0, "steps": 0}
        async with lock:
            gen = self._turn_body(dialog_id, message, page_url, t0, usage, state)
            try:
                async for ev in gen:
                    yield ev
            finally:
                await gen.aclose()
                if not state["usage_saved"]:  # the client aborted the stream: keep the cost and the trace
                    ms = int((time.monotonic() - t0) * 1000)
                    self.store.add_usage(dialog_id, usage["calls"], usage["tokens_in"], usage["tokens_out"],
                                         usage["cost_rub"], usage["tokens_cached"])
                    self.store.add_step(dialog_id, state["turn_no"], state["steps"] + 1, "aborted", {},
                                        "клиент прервал ответ", 0, ms)
                    self.store.touch(dialog_id, add_ms=ms)

    # ------------------------------------------------------------------ model calls

    async def _chat(self, messages: list[dict], usage: dict, t0: float, tools: Any = None, **kw) -> Any:
        remaining = self.turn_deadline - (time.monotonic() - t0)
        if remaining <= 0.5:
            raise TimeoutError("turn deadline")
        try:
            resp = await asyncio.wait_for(self.llm.chat(messages, tools=tools, **kw),
                                          timeout=min(self.call_timeout, remaining))
        except asyncio.TimeoutError as e:
            raise TimeoutError("model call timeout") from e
        usage["calls"] += 1
        usage["tokens_in"] += resp.usage.tokens_in
        usage["tokens_out"] += resp.usage.tokens_out
        usage["tokens_cached"] += int(getattr(resp.usage, "cached", 0) or 0)
        usage["cost_rub"] += to_rub(resp.usage.cost, resp.usage.currency)
        return resp

    async def _ensure_summary(self, dialog_id: str, usage: dict, t0: float) -> None:
        """Rolling summary of the messages that left the window: one cheap model call, code fallback."""
        old, covered = self.store.old_messages(dialog_id)
        if not old or covered >= len(old):
            return
        prev = (self.store.get(dialog_id) or {}).get("summary") if covered else ""
        text = "\n".join(self.store.transcript(old, chars=600))
        msgs = [{"role": "system", "content": prompts.SUMMARY_PROMPT},
                {"role": "user", "content": (f"Прошлая сводка:\n{prev}\n\n" if prev else "") + f"Сообщения:\n{text}"}]
        try:
            resp = await self._chat(msgs, usage, t0, tools=None, max_tokens=300, temperature=0.0,
                                    **({"model": os.environ["SUMMARY_MODEL"]} if os.getenv("SUMMARY_MODEL") else {}))
            summary = (resp.content or "").strip()
            if summary:
                self.store.set_summary(dialog_id, summary[:1500], len(old))
        except (LLMError, TimeoutError, Exception) as e:  # noqa: BLE001  the code fallback covers it
            log.warning("summary call failed dialog=%s: %s", dialog_id, e)

    # ------------------------------------------------------------------ the turn

    async def _turn_body(self, dialog_id: str, message: str, page_url: str | None, t0: float,
                         usage: dict, state: dict) -> AsyncIterator[Event]:
        yield Event("step", {"n": 0, "tool": "start", "args": {}, "result_summary": "запрос принят", "ms": 0,
                             "dialog_id": dialog_id})
        masked = mask_pii(message)
        self.store.add_message(dialog_id, "user", message, masked=masked)
        dialog = self.store.get(dialog_id)
        turn_no = dialog["turns"] + 1
        state["turn_no"] = turn_no
        self.store.touch(dialog_id, page_url=page_url, turn=True)
        seen = self.store.get_seen(dialog_id)
        slots = dialog["slots"]
        ctx = ToolContext(catalog=self.catalog, kb=self.kb, kp_builder=self.kp_builder, store=self.store,
                          dialog_id=dialog_id, seen=seen, picks=dict(dialog["picks"]), client_text=masked,
                          dialog_slots=dict(slots))
        if PRIVATE_RE.search(masked) and not slots.get("legal_form"):
            ctx.slot_updates["legal_form"] = "физлицо"
        lang = detect_lang(masked) or slots.get("lang") or "ru"
        if lang != slots.get("lang"):
            ctx.slot_updates["lang"] = lang

        if INJECTION_RE.search(message):
            answer = {"text": prompts.REFUSAL, "cards": [], "quick_replies": [], "sources": [], "handoff": False,
                      "_outcome": "refuse"}
            self.store.add_step(dialog_id, turn_no, 1, "guard", {}, "отказ: попытка сменить инструкции")
            async for ev in self._finish(dialog_id, ctx, answer, usage, t0, dialog, masked, state):
                yield ev
            return

        answer: dict | None = None
        reason = None
        n = 0
        url = page_url or dialog["page_url"]
        page_info = slots.get("page_info") if slots.get("page_checked") == url else None
        if url and page_info is None:  # resolved once per page by code: no model step for it
            page_info = await asyncio.to_thread(page_context, ctx, url)
            ctx.slot_updates.update({"page_checked": url, "page_info": page_info})
        try:
            await self._ensure_summary(dialog_id, usage, t0)
            summary, recent = self.store.history_for_model(dialog_id)
            messages: list[dict] = [
                {"role": "system", "content": self.system_prompt},
                {"role": "system", "content": prompts.context_message(
                    {**slots, **{k: v for k, v in ctx.slot_updates.items() if v}}, summary,
                    page_url or dialog["page_url"], int(slots.get("questions_asked", 0)),
                    proposed=bool(slots.get("proposed")), lang=lang, page_info=page_info,
                    codes=article_codes(masked))},
                *recent,
            ]
            retries = 0
            checker_retries = 0
            for step in range(self.max_steps + 1):
                forced = step == self.max_steps
                if forced:
                    messages.append({"role": "user", "content": prompts.LIMIT_TEXT})
                resp = await self._chat(messages, usage, t0, tools=None if forced else TOOL_SCHEMAS)
                cost_rub = to_rub(resp.usage.cost, resp.usage.currency)
                cached = int(getattr(resp.usage, "cached", 0) or 0)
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
                        state["steps"] = n
                        results[call.id] = res
                        tin = resp.usage.tokens_in if first else 0
                        tout = resp.usage.tokens_out if first else 0
                        self.store.add_step(dialog_id, turn_no, n, call.name, call.arguments, res.summary,
                                            len(res.content), res.ms, tin, tout, cost_rub if first else 0.0,
                                            cached if first else 0)
                        self._log({"dialog_id": dialog_id, "turn": turn_no, "n": n, "tool": call.name,
                                   "args": call.arguments, "size": len(res.content), "ms": res.ms,
                                   "tokens_in": tin, "tokens_out": tout, "tokens_cached": cached if first else 0,
                                   "cost_rub": cost_rub if first else 0.0, "llm_ms": resp.ms if first else 0})
                        first = False
                        yield Event("step", {"n": n, "tool": call.name, "args": call.arguments,
                                             "result_summary": res.summary, "ms": res.ms})
                    for c in resp.tool_calls:
                        messages.append({"role": "tool", "tool_call_id": c.id, "name": c.name,
                                         "content": results[c.id].content})
                    continue
                check = check_answer(resp.content or "", ctx.seen, client_text=masked, base_vocab=self._base_vocab,
                                     picks=ctx.picks, lang=lang)
                errors = list(check.errors)
                fix: dict = {}
                cand = check.answer
                ok_now = check.ok
                if not check.ok and cand is not None and set(errors) <= set(check.soft):
                    # soft errors only (a card reference, a price with no card, the client's own version):
                    # the server fixes them itself, no second model call
                    cand, errors, ok_now = apply_soft_fix(cand, check.soft_fix), [], True
                    self._log({"dialog_id": dialog_id, "turn": turn_no, "tool": "soft_fix", "errors": check.errors})
                if ok_now:
                    errors, fix, now = self._guards(cand, ctx, dialog, masked)
                    if errors and now:  # every failed guard has a safe server fix: apply it, no retry
                        self._log({"dialog_id": dialog_id, "turn": turn_no, "tool": "guard_fix", "errors": errors})
                        answer = {**cand, **fix}
                        break
                if not errors:
                    answer = cand
                    break
                n += 1
                state["steps"] = n
                kind = "checker" if not ok_now else "guard"
                self.store.add_step(dialog_id, turn_no, n, kind, {"errors": errors},
                                    f"ответ отклонён: {len(errors)} ошибок", 0, 0,
                                    resp.usage.tokens_in, resp.usage.tokens_out, cost_rub, cached)
                self._log({"dialog_id": dialog_id, "turn": turn_no, "tool": kind, "errors": errors,
                           "raw": (resp.content or "")[:500]})
                log.warning("%s failed dialog=%s errors=%s", kind, dialog_id, errors)
                yield Event("step", {"n": n, "tool": kind, "args": {},
                                     "result_summary": "проверка ответа: " + "; ".join(errors)[:200], "ms": 0})
                # the checker gets one retry; the guards get up to two (they fire on different rules)
                if forced or (not ok_now and checker_retries >= 1) or (ok_now and retries >= 2):
                    if ok_now:  # the answer is safe; the guard rule is applied by the server
                        answer = {**cand, **fix}
                    else:
                        reason = "ответ не прошёл проверку"
                    break
                retries += 1
                # a broken JSON answer does not use up the checker retry (the step limit still bounds it)
                checker_retries += 0 if ok_now or check.answer is None else 1
                messages.append({"role": "assistant", "content": resp.content or ""})
                messages.append({"role": "user", "content": prompts.RETRY_TEXT.format(
                    errors="\n".join(f"- {e}" for e in errors))})
        except TimeoutError as e:
            log.warning("deadline dialog=%s: %s", dialog_id, e)
            self._log({"dialog_id": dialog_id, "turn": turn_no, "tool": "deadline", "error": str(e)})
            answer = self._partial_answer(ctx, dialog)
        except LLMError as e:
            log.error("llm error dialog=%s: %s", dialog_id, e)
            self._log({"dialog_id": dialog_id, "turn": turn_no, "tool": "llm_error", "error": str(e)})
            reason = "сбой модели"
        if answer is None:
            reason = reason or "лимит шагов"
            answer = {"text": prompts.SAFE_TEXT, "cards": [], "quick_replies": [], "sources": [], "handoff": True,
                      "_reason": reason}
        async for ev in self._finish(dialog_id, ctx, answer, usage, t0, dialog, masked, state):
            yield ev

    def _partial_answer(self, ctx: ToolContext, dialog: dict) -> dict:
        if ctx.kp_url:  # the КП is built: its rows are the answer
            return {"text": prompts.PARTIAL_TEXT_KP, "cards": list(ctx.kp_offer_ids)[:8],
                    "quick_replies": ["Передать менеджеру"], "sources": [], "handoff": False, "_kp_only": True}
        new = [oid for oid, p in ctx.picks.items()
               if oid not in dialog["picks"] and not p.get("candidate")] + ctx.list_cards
        cards = list(dict.fromkeys(new))[:4]
        text = prompts.PARTIAL_TEXT_CARDS if cards else prompts.PARTIAL_TEXT
        return {"text": text, "cards": cards, "quick_replies": ["Передать менеджеру", "Продолжить подбор"],
                "sources": [], "handoff": False}

    # ------------------------------------------------------------------ guards

    def _is_private(self, ctx: ToolContext) -> bool:
        lf = str(ctx.slot_updates.get("legal_form") or ctx.dialog_slots.get("legal_form") or "").lower()
        return "физ" in lf or "частн" in lf or bool(PRIVATE_RE.search(ctx.client_text or ""))

    def _offer(self, oid: str) -> dict:
        return as_dict(self.catalog.get_offer(str(oid))) or {}

    @staticmethod
    def _unknown_product(masked: str, ctx: ToolContext) -> bool:
        brands = [t for t in re.findall(r"[A-Za-z][A-Za-z0-9+]{3,}", masked)
                  if t.lower() not in COMMON_LATIN and t.lower() not in EN_COMMON]
        return bool(brands) and not any(b.lower() in ctx.seen.vocab for b in brands)

    def _band_only(self, card_ids: list[str]) -> bool:
        """True when 2+ cards are offers of one line with the same slots and different quantity bands."""
        if len(card_ids) < 2:
            return False
        offers = [self._offer(c) for c in card_ids]
        keys = {(g(o, "line_id"), g(o, "license_kind"), g(o, "term_months"), g(o, "org_type"), g(o, "edition"))
                for o in offers}
        bands = {(g(o, "band_from", "qty_min"), g(o, "band_to", "qty_max")) for o in offers}
        return len(keys) == 1 and len(bands) == len(offers)

    def _vendor(self, oid: str) -> str | None:
        d = self._offer(oid)
        v = g(d, "vendor")
        if v is None and g(d, "line_id") and callable(getattr(self.catalog, "get_line", None)):
            try:
                v = g(as_dict(self.catalog.get_line(str(d["line_id"]))) or {}, "vendor")
            except Exception:  # optional method
                v = None
        return str(v) if v else None

    def _family(self, oid: str) -> str:
        d = self._offer(oid)
        return str(g(d, "family_id", "line_id", default=""))

    def _need_mode(self, ctx: ToolContext, dialog: dict, cards: list[str] | None = None) -> bool:
        if ctx.variant_ids:
            return True
        if not (ctx.slot_updates.get("need") or ctx.dialog_slots.get("need")):
            return False
        first = next((m for m in self.store.messages(dialog["id"]) if m["role"] == "user"), None)
        first_text = (first or {}).get("masked") or ctx.client_text
        if re.search(r"https?://|\*|\b(?=[A-Za-z0-9-]*\d)(?=[A-Za-z0-9-]*[A-Za-z])[A-Za-z0-9-]{6,}\b", first_text):
            return False  # an article, a wildcard or a shop link: the client knows the product
        first_vocab = set(norm_tokens(first_text))
        # «крипто про», «руто кен»: the client's words with no spaces and hyphens hold the brand
        first_sq = re.sub(r"[\s\-]+", "", first_text.lower().replace("ё", "е"))
        for oid in list(ctx.picks) + list(cards or []):
            d = self._offer(oid)
            words = [w for w in norm_tokens(f"{g(d, 'display_name', 'name', default='')} {g(d, 'vendor', default='')}")
                     if len(w) >= 4 and re.match(r"[a-z]", w)]
            if any(w in first_vocab for w in words):
                return False
            brands = [w for w in norm_tokens(f"{g(d, 'display_name', 'name', default='')} {self._vendor(oid) or ''}")
                      if len(w) >= 6 and w not in GENERIC_WORDS]
            if any(w[:6] in first_sq for w in brands):
                return False
        return True

    def _guards(self, ans: dict, ctx: ToolContext, dialog: dict, masked: str) -> tuple[list[str], dict, bool]:
        """Code rules on a checked answer. Returns (errors, the server fix, now).

        now = True when every failed rule has a safe server fix (a hand-off flag, a dropped promise, the
        second variant card): the loop applies the fix at once and makes no second model call."""
        errors: list[str] = []
        fix: dict = {}
        now_ok: list[str] = []  # errors whose fix needs no model
        slots = dialog["slots"]
        text = ans["text"]
        cards = ans["cards"]
        handoff = ans["handoff"] or ctx.handoff is not None
        # 1. at most 3 questions before the first proposal
        if (not slots.get("proposed") and int(slots.get("questions_asked", 0)) >= MAX_QUESTIONS
                and is_question(ans) and not handoff and not ctx.list_cards):
            errors.append("лимит 3 уточняющих вопроса исчерпан: не задавай новый вопрос, предложи варианты "
                          "карточками с допущениями (назови допущения в тексте) или передай менеджеру")
        # 2. the first proposal for a need: one question first, then two distinct priced variants in one answer
        if cards and not slots.get("proposed") and self._need_mode(ctx, dialog, cards):
            if int(slots.get("questions_asked", 0)) == 0 and not ctx.list_items:
                errors.append("клиент не знает продукт: перед первым предложением задай ОДИН уточняющий вопрос "
                              "(инфраструктура: почтовый сервер, ОС, облако или своё), без карточек")
            elif len(cards) < 2:
                errors.append("клиент не знает продукт: первое предложение = 2 варианта (две карточки) с "
                              "причиной на каждый; вызови need_variants")
                other = [v for v in ctx.variant_ids if v not in cards]
                if other:  # need_variants of this turn holds the second variant: show its card
                    fix["cards"] = list(cards) + other[:1]
                    now_ok.append(errors[-1])
            else:
                a, b = self._offer(cards[0]), self._offer(cards[1])
                if (g(a, "vendor") == g(b, "vendor") and str(g(a, "price")) == str(g(b, "price"))):
                    errors.append("два варианта одного вендора по одной цене: нужен другой вендор или уровень "
                                  "(need_variants)")
        # 3. the analog question needs a source
        if ANALOG_RE.search(masked) and not ans["sources"]:
            errors.append("вопрос об аналоге или российском ПО: ответь по find_analogs и укажи source_id "
                          "(ru:... или offer:...) в sources; если предложенный продукт сам российский, скажи это "
                          "первым")
        # 4. a value the client asked for that the catalog does not have: say it in this answer
        if ctx.absent and not STRONG_NEG_RE.search(PH_RE.sub("", text)):
            vals = ", ".join(sorted(set(a.split("=", 1)[-1] for a in ctx.absent)))
            errors.append(f"инструмент сообщил, что «{vals}» в каталоге нет: скажи это прямо (словом «нет») и "
                          f"назови реальные варианты из nearest")
        # 4b. a contradiction: offer what the same product family has, not another product without asking
        if cards and ctx.absent_families:
            # a same-vendor line that holds the asked value exactly (the client named only the vendor) is allowed
            # and so is a line of an offer that the client's own article matched (one article in two lines)
            other = [c for c in cards if self._family(c) not in ctx.absent_families
                     and str(g(self._offer(c), "line_id", default="")) not in ctx.list_lines
                     and not (self._vendor(c) in ctx.absent_vendors
                              and str(g(self._offer(c), "line_id", default="")) in ctx.exact_lines)]
            if other:
                errors.append(f"клиент просил значение, которого у продукта нет: предложи то, что есть у ЭТОГО же "
                              f"продукта; другой продукт ({', '.join(other)}) — только вопросом, без карточки")
                fix["cards"] = [c for c in cards if c not in other]
        # 4c. the client's own product or edition word is said to be absent, and a card of something else is shown
        #     in the first proposal: offer the substitute by a question first (c-unknown-edition)
        if cards and not slots.get("proposed") and not ctx.absent_families and not ctx.list_items:
            client_only = {t for t in norm_tokens(masked) if t.isalpha() and len(t) >= 4} - ctx.seen.vocab
            client_only = {t for t in client_only if t[:5] not in ctx.seen.vocab}
            for m in SENT_RE.finditer(PH_RE.sub("", text)):
                sent = m.group(0)
                if STRONG_NEG_RE.search(sent) and client_only & set(norm_tokens(sent)):
                    errors.append("клиент назвал то, чего в каталоге нет: другой продукт или редакцию предложи "
                                  "вопросом, без карточки (назови реальные варианты словами)")
                    fix["cards"] = []
                    break
        # 5. no claim of absence that the tools did not make
        if (ABSENCE_RE.search(text) and not ctx.absent
                and not ({"no_match", "quantity_out_of_band"} & set(ctx.statuses))
                and not any(i["status"] == "not_found" for i in ctx.list_items)):
            client_only = set(norm_tokens(masked)) - ctx.seen.vocab
            sent_tokens = set(norm_tokens(text))
            if not (client_only & sent_tokens - {"нет", "не"}):
                errors.append("не утверждай, что срока, редакции или лицензии нет: инструменты этого не сообщали; "
                              "проверь pick_offer с этими slots")
        # 6. a promise of a manager needs the hand-off; special terms go to a manager
        if not handoff and not ctx.kp_url and PROMISE_RE.search(text):
            errors.append("текст обещает менеджера: поставь handoff=true (вызови handoff со сводкой) или убери "
                          "обещание")
            now_ok.append(errors[-1])
            cut = drop_promises(text)
            if cards or (cut != text and "?" in cut):
                # a loose «менеджер уточнит» next to an offer or a question: the dialog goes on, the promise goes
                fix["text"] = cut
            else:
                fix["handoff"] = True
        special = SPECIAL_RE.search(masked)
        if not handoff and special:
            errors.append("особые условия (скидка, отсрочка, госзакупка, договорная цена) решает менеджер: вызови "
                          "handoff со сводкой и скажи клиенту, что менеджер ответит здесь")
            now_ok.append(errors[-1])
            fix["handoff"] = True
            word = re.search(r"[\wё-]*" + re.escape(special.group(0)) + r"[\wё-]*", masked, re.IGNORECASE)
            fix["_reason"] = f"особые условия: {(word or special).group(0).lower()}"
            if "менеджер" not in fix.get("text", text).lower():
                fix["text"] = (fix.get("text", text) + "\n" + prompts.HANDOFF_ADD_TEXT).strip()
        # 6b. a quantity above the largest band: the manager gives the price of such a volume
        if ctx.over_band and not handoff:
            errors.append(f"количество {ctx.over_band['quantity']} больше самого большого диапазона (до "
                          f"{ctx.over_band['max']}): вызови handoff со сводкой, скажи это клиенту, не предлагай "
                          f"меньший диапазон")
            fix["handoff"] = True
            fix["cards"] = []
            fix["_reason"] = f"количество {ctx.over_band['quantity']} больше диапазонов каталога"
        # 7. a private person and a legal-only position
        if cards and self._is_private(ctx):
            legal = [c for c in cards if str(g(self._offer(c), "buyer", default="")) == "legal"]
            if legal:
                errors.append(f"клиент частное лицо, а позиции {', '.join(legal)} продаются только юрлицам: скажи "
                              f"это одной фразой и предложи подходящую альтернативу (catalog_search, find_analogs) "
                              f"или передай менеджеру")
                fix["handoff"] = True
        # 8. a card priced for a quantity the client never named, before the question limit: ask instead
        made_up = sorted(q for q in ctx.qty_args | ({int(ctx.slot_updates["quantity"])}
                                                   if ctx.slot_updates.get("quantity") else set())
                         if q > 1 and str(q) not in self._client_numbers(ctx, dialog))
        priced_text = bool(re.search(r"\{\{\s*(?:price|total)\s*:", text))
        if (made_up and (cards or priced_text) and not ctx.dialog_slots.get("quantity")
                and not slots.get("proposed") and not ctx.kp_url
                and int(slots.get("questions_asked", 0)) < MAX_QUESTIONS):
            errors.append(f"количество {made_up[0]} клиент не называл: не показывай цену или карточку «для примера», "
                          f"спроси количество одним вопросом (можно назвать реальные пакеты или диапазоны)")
            fix["cards"] = []
            fix["text"] = strip_priced_sentences(fix.get("text", text))
        # 9. the client writes English: the text is English
        if (ctx.slot_updates.get("lang") or ctx.dialog_slots.get("lang")) == "en":
            body = PH_RE.sub("", text)
            if len(re.findall(r"[А-Яа-яЁё]", body)) > len(re.findall(r"[A-Za-z]", body)):
                errors.append("клиент пишет по-английски: напиши text и quick_replies по-английски "
                              "(названия продуктов можно оставить как в каталоге)")
        return errors, fix, bool(errors) and set(errors) <= set(now_ok)

    def _client_numbers(self, ctx: ToolContext, dialog: dict) -> set[str]:
        texts = [m.get("masked") or m.get("content") or "" for m in self.store.messages(dialog["id"])
                 if m["role"] == "user"] + [ctx.client_text or ""]
        return {str(int(x)) for t in texts for x in re.findall(r"\d+", t)}

    # ------------------------------------------------------------------ server fixes and the answer

    def _auto_price(self, ctx: ToolContext, cards: list[str], qty: Any) -> None:
        """Every card gets a priced pick of this dialog when the quantity is known."""
        try:
            q = int(qty) if qty not in (None, "") else None
        except (TypeError, ValueError):
            q = None
        if not q:
            return
        for oid in cards:
            if oid in ctx.picks:
                continue
            pr = price_offer(self.catalog, oid, q)
            if g(pr, "status") == "exact" and g(pr, "total") is not None:
                d = as_dict(g(pr, "offer")) or self._offer(oid)
                ctx.picks[oid] = {"quantity": g(pr, "quantity"), "unit_price": str(g(pr, "unit_price")),
                                  "total": str(Decimal(str(g(pr, "total"))).quantize(Decimal("0.01"))),
                                  "covers": g(pr, "covers"), "unit": g(d, "price_unit"),
                                  "explain": g(pr, "explain"), "name": g(d, "display_name", "name")}

    def _render_placeholders(self, text: str, picks: dict) -> str:
        def sub(m: re.Match) -> str:
            kind, oid = m.group(1), m.group(2)
            p = picks.get(oid) or {}
            d = self._offer(oid)
            if kind == "name":
                return str(g(d, "display_name", "name", default=oid))
            if kind == "price":
                price = g(d, "price")
                return _money(price) if price not in (None, "", 0, "0") else "цена по запросу"
            if kind == "total":
                return _money(p["total"]) if p.get("total") else "цена по запросу"
            if kind == "qty":
                return str(p.get("quantity") or "")
            if kind == "covers":
                return str(p.get("covers") or p.get("quantity") or "")
            return m.group(0)
        return PH_RE.sub(sub, text)

    async def _finish(self, dialog_id: str, ctx: ToolContext, answer: dict, usage: dict, t0: float,
                      dialog: dict, masked: str, state: dict) -> AsyncIterator[Event]:
        slot_upd = {k: v for k, v in ctx.slot_updates.items() if v is not None}
        for k in ANSWER_SLOT_KEYS:
            v = (answer.get("slots") or {}).get(k)
            if v not in (None, "", "null"):
                slot_upd[k] = v
        slots_now = dialog["slots"]
        qty = slot_upd.get("quantity") or slots_now.get("quantity")
        text = answer["text"]
        card_ids = list(answer["cards"])
        # list positions: one card per found item and a status line for each missing one
        listed = len(ctx.list_items) >= 2 or any(
            "*" in i["code"] or i["status"] == "candidates" for i in ctx.list_items) or (
            ctx.list_items and not any(i["code"].startswith("http") for i in ctx.list_items) and "?" not in text)
        if ctx.list_cards and listed and not answer.get("_kp_only") and (not card_ids or len(ctx.list_items) >= 2):
            card_ids = list(dict.fromkeys(card_ids + ctx.list_cards))
            if len(ctx.list_items) >= 2:
                low = text.lower()
                missing = [i["code"] for i in ctx.list_items
                           if i["status"] == "not_found" and i["code"].lower()[:15] not in low]
                if missing:
                    text += "\n" + "\n".join(f"• {c}: в каталоге не нашёл" for c in missing)
        # an ambiguous pick with no clean slot (several names): show the priced options and ask which one
        if not card_ids and ctx.split and ctx.split.get("slot") == "variant" and ctx.split.get("candidates"):
            card_ids = [c for c in ctx.split["candidates"] if c in ctx.picks][:4]
        # an analog answer with no card: show the priced analogs (up to 3) that find_analogs picked
        if not card_ids and ctx.analog_cards and ANALOG_RE.search(masked) and not handoff_flag(answer, ctx):
            card_ids = list(dict.fromkeys(ctx.analog_cards))[:3]
        # options of one position that differ only by the quantity band, quantity unknown: the answer is the
        # quantity question; band cards with no quantity are not a proposal (r-102734)
        if not qty and "?" in text and not ctx.kp_offer_ids and self._band_only(card_ids):
            text = strip_priced_sentences(text, set(card_ids))
            card_ids = []
        if ctx.kp_offer_ids:  # the КП of this turn and the cards show the same rows
            card_ids = list(ctx.kp_offer_ids)
        card_ids = card_ids[:8]
        self._auto_price(ctx, card_ids, qty)
        cards = [c for c in (render_card(self.catalog, oid, ctx.picks, None) for oid in card_ids) if c]
        handoff = bool(answer.get("handoff")) or ctx.handoff is not None
        # cards with no price at all: the manager gives the price
        if cards and all(not c.get("price") for c in cards) and not handoff:
            handoff = True
            text += "\n" + prompts.NO_PRICE_TEXT
        # the line has no prices at all: the manager gives the price
        if not cards and not handoff and "no_price_line" in ctx.statuses:
            handoff = True
            text += "\n" + prompts.NO_PRICE_TEXT
        # the client named a product that no tool knows (no brand word of the client in the results): hand over
        if not handoff and NOT_FOUND_RE.search(text) and self._unknown_product(masked, ctx):
            handoff = True
            text += "\n" + prompts.HANDOFF_ADD_TEXT
        quick = [KIND_LABELS.get(x) or ORG_LABELS.get(x) or x for x in answer["quick_replies"]]
        if ctx.split and not cards and "?" in text and ctx.split.get("values"):
            quick = [slot_label(ctx.split["slot"], v) for v in ctx.split["values"]][:4]
        text = self._render_placeholders(text, ctx.picks)
        if not cards and not slots_now.get("proposed") and "?" in text:
            slot_upd["questions_asked"] = int(slots_now.get("questions_asked", 0)) + 1
        if cards:
            slot_upd["proposed"] = True
            slot_upd["chosen_offers"] = [c["offer_id"] for c in cards]
        merged_slots = self.store.update_slots(dialog_id, slot_upd)
        self.store.save_seen(dialog_id, ctx.seen)
        self.store.save_picks(dialog_id, ctx.picks)
        if handoff and self.store.get(dialog_id)["status"] != "handoff":
            reason = answer.get("_reason") or ("агент передал менеджеру")
            self.store.set_status(dialog_id, "handoff", reason=reason,
                                  summary=handoff_summary(merged_slots, ctx.picks, reason, text[:300], masked,
                                                          ctx.seen))
        outcome = answer.get("_outcome") or (
            "handoff" if handoff else "offer" if cards else
            "kb" if any(str(s).startswith(("kb:", "kbm:")) for s in answer["sources"]) else "clarify")
        self.store.set_outcome(dialog_id, outcome)
        out = {"text": text, "cards": cards, "quick_replies": quick,
               "sources": render_sources(ctx.seen, answer["sources"]), "handoff": handoff,
               "kp_url": ctx.kp_url}
        meta = {"cards": [c["offer_id"] for c in cards], "sources": answer["sources"],
                "quick_replies": quick, "kp_url": ctx.kp_url, "handoff": handoff, "outcome": outcome}
        if self.mode == "assist":
            self.store.set_draft(dialog_id, {**out, "meta": meta})
            out = {"text": prompts.ASSIST_TEXT, "cards": [], "quick_replies": [], "sources": [],
                   "handoff": False, "kp_url": None, "pending": True}
        else:
            self.store.add_message(dialog_id, "assistant", text, meta={**meta, "rendered": out})
        ms = int((time.monotonic() - t0) * 1000)
        self.store.touch(dialog_id, add_ms=ms)
        self.store.add_usage(dialog_id, usage["calls"], usage["tokens_in"], usage["tokens_out"], usage["cost_rub"],
                             usage["tokens_cached"])
        state["usage_saved"] = True
        yield Event("answer", out)
        yield Event("done", {"dialog_id": dialog_id, "usage": {**usage, "cost_rub": round(usage["cost_rub"], 5)},
                             "ms": ms})
