"""Wave 15 (organizer, 27.11): after-purchase problems and the manager-entry source line.

After-purchase problem (key not received, key not activated, refund): the first answer is the instruction of the
knowledge base with its source, the line «Если не помогло, напишите — передам менеджеру» and the operator button; no
hand-off. The client's next message that says it did not help hands the dialog to a manager. A complaint goes to a
manager at once (policy.is_complaint, earlier in the turn).
"""
from __future__ import annotations

import re
from typing import Any

from app.agent.policy import OPERATOR_BUTTON

NOT_HELPED_LINE = "Если не помогло, напишите — передам менеджеру."

KEY_RE = re.compile(r"ключ\w*\s+(?:[а-яёa-z.]+\s+)?(?:(?:так\s+и|вс[её]\s+ещ[её]|ещ[её]|до\s+сих\s+пор|пока)\s+)?не\s+(?:приш|получ|пришл)|"
                    r"не\s+(?:приш|получ)\w*\s+(?:\w+\s+)?ключ|где\s+(?:мой\s+|наш\s+)?ключ|"
                    r"(?:лицензи|дистрибутив)\w*\s+(?:так\s+и\s+)?не\s+приш", re.I)
ACT_RE = re.compile(r"не\s+активир|не\s+активац|ошибк\w*\s+(?:при\s+)?активац|активаци\w*\s+не\s+(?:проход|работ|удал|прош)|"
                    r"ключ\w*\s+не\s+(?:подход|работ|принима|вводит)", re.I)
REFUND_RE = re.compile(r"возврат|вернуть\s+(?:деньг|лиценз|оплат|средств)|отказ\w*\s+от\s+(?:заказ|покупк|лиценз)", re.I)
NOT_HELPED_RE = re.compile(r"не\s+помог|не\s+помож|не\s+сработ|не\s+вышл|не\s+получил|не\s+получа|не\s+наш[её]?л|"
                           r"не\s+нахож|вс[её]\s+равно|так\s+и\s+не|по-прежнему|по\s+прежнему|ничего\s+не\s+(?:приш|измен)|"
                           r"там\s+нет|нет\s+там|didn.?t\s+help|not\s+help", re.I)
# a topic per first message: the knowledge base entries of its instruction, in order
ENTRIES = {"key": ["key_not_received"], "activation": ["key_not_received", "tech_support_install"],
           "refund": ["refund"]}


def topic(text: str) -> str | None:
    """key | activation | refund for an after-purchase problem in one short message, else None."""
    t = text or ""
    from app.kb.kb import split_parts  # noqa: PLC0415
    if len(t) > 400 or t.count("?") > 1 or len(split_parts(t)) > 1:
        return None  # a long or several-part message goes the usual way (two-part KB answers, lists)
    if ACT_RE.search(t):
        return "activation"
    if KEY_RE.search(t):
        return "key"
    if REFUND_RE.search(t):
        return "refund"
    return None


def not_helped(text: str) -> bool:
    return bool(NOT_HELPED_RE.search(text or ""))


def problem_said(text: str) -> bool:
    """An after-purchase problem anywhere in a message (no length limit, unlike topic)."""
    t = text or ""
    return bool(ACT_RE.search(t) or KEY_RE.search(t) or REFUND_RE.search(t))


def kbm_title(entry: dict) -> str:
    """The source line of a manager entry: «ответ менеджера магазина от ДД.ММ.ГГГГ»."""
    day = entry.get("date_ru") or ""
    if not day and entry.get("date"):
        y, m, d = str(entry["date"])[:10].split("-")
        day = f"{d}.{m}.{y}"
    return f"ответ менеджера магазина от {day}".strip()


def vendor_of(catalog: Any, text: str) -> str | None:
    """The catalog vendor the text names (catalog.vendor_known), else None; never raises."""
    fn = getattr(catalog, "vendor_known", None)
    if not callable(fn):
        return None
    try:
        hit = fn(text or "")
    except Exception:  # noqa: BLE001  a fake or a broken catalog: no vendor
        return None
    return str(getattr(hit, "vendor", "") or "") or None


def instruction(kb: Any, kind: str) -> dict | None:
    """The first after-purchase answer from the knowledge base entries of the topic, or None when the base lacks
    them. Returns {text, sources: [(source_id, title, url)], quick_replies}."""
    get = getattr(kb, "entry", None)
    if not callable(get):
        return None
    parts, sources = [], []
    for eid in ENTRIES.get(kind, []):
        e = get(eid)
        if not e:
            continue
        parts.append(" ".join(str(e["answer"]).split()))
        sources.append((f"kb:{eid}", e.get("source_title") or "база знаний", e.get("source_url")))
    if not parts:
        return None
    return {"text": " ".join(parts) + "\n\n" + NOT_HELPED_LINE, "sources": sources,
            "quick_replies": [OPERATOR_BUTTON]}
