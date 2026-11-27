"""Simulated client. Rules first; a model only when no rule matches (counted apart from the agent's cost)."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

import httpx

SLOT_RULES: list[tuple[str, re.Pattern]] = [
    ("quantity", re.compile(r"сколько|количеств|пользовател|узл|устройств|компьютер|сотрудник|рабочих мест|\bпк\b|\bшт|ящик|ядер|лицензий", re.I)),
    ("term", re.compile(r"срок|период|на какое время|\bгод|месяц|бессрочн|подписк", re.I)),
    ("license_kind", re.compile(r"новая|новую|новой|продлен|обновлен|первичн|cross|кросс|тип лиценз", re.I)),
    ("org_type", re.compile(r"тип организац|коммерческ|образоват|академ|государств|бюджетн|некоммерч|учрежден", re.I)),
    ("legal_form", re.compile(r"юр\.?\s*лиц|физ\.?\s*лиц|частн\w* лиц|\bип\b|для дома|домашн|для себя", re.I)),
    ("edition", re.compile(r"редакц|верси|издани|какой именно|какую именно|какой продукт|какое решение|линейк", re.I)),
    ("platform", re.compile(r"платформ|операционн|windows|linux|macos|\bmac\b|рабоч\w+ станц|на сервер|серверн", re.I)),
    ("budget", re.compile(r"бюджет|сколько готовы|ценов\w+ диапазон", re.I)),
    ("infrastructure", re.compile(r"инфраструктур|почтов\w+ сервер|файлов\w+ сервер|exchange|сколько серверов|что именно защищ", re.I)),
]
CHOOSE_RE = re.compile(r"какой из|какой вариант|выберите|какой (вам )?(больше )?подходит|первый или втор|какую из", re.I)
KP_ASK_RE = re.compile(r"\bкп\b|коммерческ\w+ предложени", re.I)

TEMPLATES = {
    "quantity": "Нужно на {v}.",
    "term": "Срок: {v}.",
    "license_kind": "Лицензия: {v}.",
    "org_type": "Организация: {v}.",
    "legal_form": "Покупаем как {v}.",
    "edition": "Нужно: {v}.",
    "platform": "Платформа: {v}.",
    "budget": "Бюджет {v}.",
    "infrastructure": "У нас {v}.",
}
NO_FACT = "Не важно, на ваше усмотрение."
FALLBACK = "Не знаю, подберите, пожалуйста, на ваше усмотрение."


@dataclass
class ClientLLM:
    """Optional model for unmatched questions. Same .env settings (LLM_*) as the agent."""
    enabled: bool = True
    max_calls: int = 20
    calls: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    cost: float = 0.0
    errors: list[str] = field(default_factory=list)

    async def answer(self, persona: dict, agent_text: str, first: str) -> str | None:
        base, key, model = os.getenv("LLM_BASE_URL"), os.getenv("LLM_API_KEY"), os.getenv("LLM_MODEL")
        if not (self.enabled and base and key and model) or self.calls >= self.max_calls:
            return None
        self.calls += 1
        facts = "; ".join(f"{k}: {v}" for k, v in persona.items()) or "нет данных"
        msgs = [
            {"role": "system", "content": "Ты клиент интернет-магазина ПО. Отвечай одной короткой фразой по-русски, "
                                          "только по фактам клиента. Если факта нет, скажи «не знаю». Не задавай вопросов."},
            {"role": "user", "content": f"Твой первый запрос: {first[:300]}\nФакты клиента: {facts}\n"
                                        f"Вопрос консультанта: {agent_text[:600]}\nТвой ответ:"},
        ]
        try:
            async with httpx.AsyncClient(timeout=30) as h:
                r = await h.post(base.rstrip("/") + "/chat/completions",
                                 headers={"Authorization": f"Bearer {key}"},
                                 json={"model": model, "messages": msgs, "max_tokens": 60, "temperature": 0,
                                       "usage": {"include": True}})
            r.raise_for_status()
            d = r.json()
            u = d.get("usage") or {}
            self.tokens_in += int(u.get("prompt_tokens") or 0)
            self.tokens_out += int(u.get("completion_tokens") or 0)
            self.cost += float(u.get("cost") or 0.0)
            return (d["choices"][0]["message"]["content"] or "").strip()[:300] or None
        except Exception as e:  # the client falls back to a fixed phrase
            self.errors.append(f"{type(e).__name__}: {str(e)[:120]}")
            return None


def slot_reply(persona: dict, text: str, quick: list[str]) -> tuple[str | None, list[str]]:
    """Answer the agent's question from the persona. Returns (reply or None, matched slots)."""
    matched = [s for s, rx in SLOT_RULES if rx.search(text)]
    # a quick reply that holds a persona value wins (the client clicks a button)
    for q in quick or []:
        ql = q.lower()
        for s in matched:
            v = str(persona.get(s) or "").lower()
            if v and (v in ql or ql in v or (s == "quantity" and re.search(rf"\b{re.escape(v)}\b", ql))):
                return q, matched
    if CHOOSE_RE.search(text):
        return ("Первый вариант." if not quick else quick[0]), matched + ["choice"]
    if not matched:
        return None, []
    parts = [TEMPLATES[s].format(v=persona[s]) for s in matched if persona.get(s) not in (None, "")]
    return (" ".join(parts) if parts else NO_FACT), matched


async def next_message(case: dict, state: dict, answer: dict, llm: ClientLLM) -> tuple[str | None, dict]:
    """Decide the client's next message. `state` keeps script index, KP request, repeats. Returns (text, meta)."""
    persona = case.get("persona") or {}
    script = case.get("script") or []
    text = answer.get("text") or ""
    cards = answer.get("cards") or []
    quick = answer.get("quick_replies") or []
    if cards or answer.get("spec_table"):  # a list table is the offer of a pasted list
        state["cards_seen"] = True
    if answer.get("kp_url"):
        state["kp_done"] = True
    meta: dict = {"rule": None}
    if answer.get("pending"):
        return None, {"rule": "stop: assist mode"}
    if state.get("kp_done") and state["script_idx"] >= len(script):
        return None, {"rule": "stop: КП made"}
    # scripted steps run once cards were shown
    open_question = "?" in text and not cards and state.get("in_step")
    # script_now (wave 15): the scripted steps run from the first answer on, with no cards (after-purchase cases)
    if (state.get("cards_seen") or case.get("script_now")) and state["script_idx"] < len(script) and not open_question:
        k = state["script_idx"]
        state["script_idx"] += 1
        state["in_step"] = True
        return script[k]["say"], {"rule": "script", "script_step": k}
    if answer.get("handoff") and not ("?" in text):
        return None, {"rule": "stop: hand-off"}
    if "?" not in text:
        if state.get("cards_seen") and case.get("agree_kp") and not state.get("kp_done") and not state.get("kp_asked"):
            state["kp_asked"] = True
            return "Подходит, оформите КП, пожалуйста.", {"rule": "agree_kp"}
        return None, {"rule": "stop: no question"}
    # the agent asks something
    if KP_ASK_RE.search(text) and cards or (KP_ASK_RE.search(text) and state.get("cards_seen")):
        if case.get("agree_kp") or state["script_idx"] > 0:
            state["kp_asked"] = True
            return "Да, оформите КП.", {"rule": "agree_kp"}
        return None, {"rule": "stop: КП not wanted"}
    if cards and not case.get("agree_kp") and not script:
        return None, {"rule": "stop: offer shown"}
    reply, slots = slot_reply(persona, text, quick)
    if reply is None:
        got = await llm.answer(persona, text, case.get("first") or "")
        if got:
            reply, meta = got, {"rule": "llm"}
        else:
            reply, meta = FALLBACK, {"rule": "fallback"}
    else:
        meta = {"rule": "slots", "slots": slots}
    key = reply.strip().lower()
    state["replies"][key] = state["replies"].get(key, 0) + 1
    if state["replies"][key] > 2:
        return None, {"rule": "stop: same reply 3 times"}
    return reply, meta


def new_state() -> dict:
    return {"script_idx": 0, "cards_seen": False, "kp_done": False, "kp_asked": False, "in_step": False, "replies": {}}
