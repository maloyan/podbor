"""Manager copilot on a hand-off: a DRAFT REPLY for the manager, never sent by itself.

Built from the dialog state only: the hand-off reason code, the slots, the cards the agent showed (they come from
the catalog tools of the step log), the open client question. One optional model call (env COPILOT_DRAFT, default
on) rewrites the code template into a natural reply from the same masked dialog the agent sees; a model text with a
money number that the cards do not hold is dropped and the template stays. With no model (or a failed call) the
code template per reason code is the draft.

The draft is made after the hand-off is stored (a background task of the chat turn, or the first open of the dialog
on the manager screen): the hand-off itself never waits for it. GET /api/manager/dialogs/{id}/copilot returns
{"status": "preparing" | "ready" | "none", "text", "source": "model" | "template", "label"}.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import logging
import os
import time
from typing import Any

from fastapi import APIRouter, Depends, Request

from app.api import opsdb
from app.api.manager import handoff_at, require_token

log = logging.getLogger("podbor.copilot")
router = APIRouter(prefix="/api/manager/dialogs")
LABEL = "черновик ответа, проверьте перед отправкой"
_TASKS: set = set()
GREETING = "Здравствуйте! Это менеджер магазина Softline, я вижу вашу переписку с ассистентом."
SYSTEM = ("Ты помогаешь менеджеру интернет-магазина программного обеспечения Softline написать первый ответ клиенту "
          "после того, как ассистент передал диалог менеджеру. Пиши от лица менеджера, по-русски, 2-4 коротких "
          "предложения, вежливо и по делу. Используй только факты из блока «Факты» и переписки. Не называй цен, сумм "
          "и сроков, которых нет в фактах. Срок ответа из шаблона сохрани. Не обещай скидок и условий. "
          "Верни только текст ответа клиенту.")


def enabled() -> bool:
    return os.getenv("COPILOT_DRAFT", "on").strip().lower() not in ("0", "off", "no", "false")


def eager() -> bool:
    """COPILOT_EAGER=1: start the draft right after the hand-off; default: on the first open of the dialog on the
    manager screen (the hand-off turn then never has one model call more)."""
    return os.getenv("COPILOT_EAGER", "0").strip() == "1"


def deadline_text(now: float | None = None) -> str:
    """«сегодня до 18:00 МСК» before 15:00 MSK on a weekday, else «до 18:00 МСК <next weekday dd.mm>»."""
    t = dt.datetime.fromtimestamp(now if now is not None else time.time(), opsdb.MSK)
    if t.weekday() < 5 and t.hour < 15:
        return "сегодня до 18:00 МСК"
    d = t + dt.timedelta(days=1)
    while d.weekday() >= 5:
        d += dt.timedelta(days=1)
    return f"до 18:00 МСК {d.strftime('%d.%m')}"


def facts(st: Any, dialog_id: str) -> dict:
    from app.agent.pii import mask_pii  # noqa: PLC0415
    d = st.get(dialog_id) or {}
    msgs = st.messages(dialog_id)
    cards: list[dict] = []
    for m in msgs:
        rd = (m.get("meta") or {}).get("rendered") or {}
        for c in rd.get("cards") or []:
            if isinstance(c, dict) and c.get("name") and all(c.get("offer_id") != x.get("offer_id") for x in cards):
                cards.append(c)
    users = [(m.get("masked") or mask_pii(m.get("content") or "")).strip() for m in msgs if m["role"] == "user"]
    from app.api.manager import kb_question  # noqa: PLC0415
    q = kb_question(d.get("handoff_summary"), msgs) or (users[-1] if users else "")
    slots = d.get("slots") or {}
    return {"code": d.get("handoff_code") or "client_request", "reason": d.get("handoff_reason") or "",
            "question": " ".join(q.split())[:300], "cards": cards[-4:], "quantity": slots.get("quantity"),
            "outside": slots.get("outside_product") or slots.get("product")}


def _names(cards: list[dict], n: int = 3) -> str:
    return "; ".join(str(c.get("name"))[:90] for c in cards[:n])


def template(f: dict, now: float | None = None) -> str:
    code, q, cards = f["code"], f["question"], f["cards"]
    when = deadline_text(now)
    unpriced = [c for c in cards if not c.get("price")]
    if code == "no_price":
        what = _names(unpriced or cards, 2) or "нужную позицию"
        return (f"{GREETING} Цены на {what} на сайте нет: уточняю цену у вендора и вернусь с ответом "
                f"{when}. Если цена подойдёт, сразу подготовлю коммерческое предложение.")
    if code == "special_terms":
        return (f"{GREETING} Вы спросили: «{q}». Проверю, какие условия мы можем предложить, и отвечу здесь {when}. "
                "Скидку 5 % по купону можно применить уже сейчас.")
    if code == "not_in_catalog":
        if cards:
            return (f"{GREETING} Такого продукта в нашем каталоге нет. Из того же класса есть: {_names(cards)}. "
                    "Подойдёт ли один из них? Если нужен именно запрошенный продукт, уточню у поставщика возможность "
                    f"поставки и отвечу {when}.")
        return (f"{GREETING} Такого продукта в нашем каталоге нет. Уточню у поставщика возможность поставки и отвечу "
                f"{when}. Подскажите, для какой задачи он нужен: так я смогу предложить и замену из каталога.")
    if code == "not_in_feed":  # wave 11, item 11d: the page names a product the price feed does not hold
        what = _names(cards, 2) or "этот товар"
        return (f"{GREETING} Товара со страницы, которую вы смотрите, сейчас нет в нашем прайс-листе, поэтому цену на "
                f"{what} уточню у поставщика и вернусь с ответом {when}. Если подойдёт, сразу подготовлю коммерческое "
                "предложение.")
    if code == "tender":
        return (f"{GREETING} По закупке через тендер: пришлите, пожалуйста, номер или ссылку на закупку и техническое "
                "задание. Я подготовлю коммерческое предложение и документы для участия.")
    if code == "documents":
        return (f"{GREETING} Какие документы нужны: договор, счёт-оферта, акт, лицензионный сертификат? "
                f"Подготовлю их и пришлю {when}.")
    if code in ("low_confidence", "checker_fallback", "model_unavailable"):
        return (f"{GREETING} Вижу ваш вопрос: «{q}». Проверю ответ по каталогу и отвечу здесь в течение нескольких "
                "минут.")
    tail = f" По подобранным позициям ({_names(cards, 2)}) могу оформить КП или ответить на вопросы." if cards else ""
    return f"{GREETING}{tail} Чем могу помочь?"


def _key(st: Any, dialog_id: str) -> str | None:
    d = st.get(dialog_id)
    if not d or d.get("status") != "handoff":
        return None
    at = handoff_at(st.messages(dialog_id)) or d.get("updated")
    return f"{float(at or 0):.3f}"


def get(st: Any, dialog_id: str) -> dict:
    key = _key(st, dialog_id)
    if key is None:
        return {"status": "none"}
    got = opsdb.rows(st, "SELECT status, text, source, code, created FROM copilot_drafts WHERE dialog_id=? AND "
                         "handoff_key=?", (dialog_id, key))
    if not got:
        return {"status": "missing", "key": key}
    r = got[0]
    return {"status": r["status"], "text": r["text"], "source": r["source"], "code": r["code"], "label": LABEL}


async def _model_text(agent: Any, st: Any, dialog_id: str, f: dict, tpl: str) -> str | None:
    llm = getattr(agent, "llm", None)
    contours = getattr(agent, "contours", None)
    if contours is not None:  # a dialog of the ru contour never reaches the cloud model, also for the draft
        try:
            llm = contours.client_for_dialog(st, dialog_id)
        except Exception as e:  # noqa: BLE001
            log.info("copilot contour client failed dialog=%s: %s", dialog_id, type(e).__name__)
            return None
    if llm is None or not enabled():
        return None
    summary, recent = st.history_for_model(dialog_id)  # masked client text, as the agent sees it
    lines = [f"Причина передачи: {f['reason'] or f['code']}", f"Вопрос клиента: «{f['question']}»"]
    for c in f["cards"]:
        lines.append(f"Позиция из каталога: {c.get('name')}" + (f", цена {c.get('price')} ₽" if c.get("price")
                                                                  else ", цены нет"))
    msgs = [{"role": "system", "content": SYSTEM}]
    if summary:
        msgs.append({"role": "user", "content": f"Сводка начала диалога: {summary}"})
    msgs += [m for m in recent if m.get("content")]
    msgs.append({"role": "user", "content": "Факты:\n" + "\n".join(lines) + f"\n\nШаблон ответа: {tpl}\n\n"
                                            "Напиши ответ менеджера клиенту."})
    try:
        resp = await asyncio.wait_for(llm.chat(msgs, tools=None, max_tokens=900, temperature=0.2),
                                      timeout=float(os.getenv("COPILOT_TIMEOUT_S", "25")))
    except Exception as e:  # noqa: BLE001  no model: the template stays
        log.info("copilot model call failed dialog=%s: %s", dialog_id, type(e).__name__)
        return None
    try:
        from app.agent.llm import to_rub  # noqa: PLC0415
        from app.api import budget  # noqa: PLC0415
        u = resp.usage
        budget.record(st, dialog_id, {"calls": 1, "tokens_in": u.tokens_in, "tokens_out": u.tokens_out,
                                      "cost_rub": to_rub(u.cost, u.currency),
                                      "provider": getattr(resp, "provider", "")},
                      getattr(resp, "ms", 0), getattr(resp, "model", "") or getattr(llm, "model", ""), "copilot")
    except Exception:  # noqa: BLE001  the cost line is a convenience
        pass
    text = " ".join((resp.content or "").split()).strip().strip('"«»')
    if not text or len(text) > 900 or text.startswith("{"):
        return None
    if getattr(resp, "finish_reason", None) == "length" or text[-1] not in ".!?…)»":
        return None  # a cut text (token limit): the template is better than half a sentence
    from app.api.review import foreign_number  # noqa: PLC0415
    if foreign_number(text, {"text": tpl, "cards": f["cards"]}):
        return None  # a price or a sum that the catalog cards do not hold: never in a draft
    return text


async def generate(agent: Any, dialog_id: str, key: str) -> None:
    st = agent.store
    try:
        f = facts(st, dialog_id)
        tpl = template(f)
        text = await _model_text(agent, st, dialog_id, f, tpl)
        src = "model" if text else "template"
        opsdb.execute(st, "UPDATE copilot_drafts SET status='ready', text=?, source=?, code=? WHERE dialog_id=? AND "
                          "handoff_key=?", (text or tpl, src, f["code"], dialog_id, key))
    except Exception as e:  # noqa: BLE001  the hand-off never depends on the draft
        log.warning("copilot draft failed dialog=%s: %s", dialog_id, e)
        opsdb.execute(st, "UPDATE copilot_drafts SET status='failed' WHERE dialog_id=? AND handoff_key=?",
                      (dialog_id, key))


def schedule(agent: Any, dialog_id: str) -> dict:
    """Start the draft for the current hand-off once (a running event loop is needed); return the current row."""
    st = agent.store
    cur = get(st, dialog_id)
    if cur["status"] != "missing":
        return cur
    key = cur["key"]
    opsdb.execute(st, "INSERT OR IGNORE INTO copilot_drafts(dialog_id, handoff_key, status, created) VALUES "
                      "(?,?,?,?)", (dialog_id, key, "preparing", time.time()))
    try:
        task = asyncio.get_running_loop().create_task(generate(agent, dialog_id, key))
        _TASKS.add(task)
        task.add_done_callback(_TASKS.discard)
    except RuntimeError:  # a sync caller: the template at once
        f = facts(st, dialog_id)
        opsdb.execute(st, "UPDATE copilot_drafts SET status='ready', text=?, source='template', code=? WHERE "
                          "dialog_id=? AND handoff_key=?", (template(f), f["code"], dialog_id, key))
    return {"status": "preparing", "label": LABEL}


async def drain() -> None:
    if _TASKS:
        await asyncio.gather(*list(_TASKS), return_exceptions=True)


@router.get("/{dialog_id}/copilot", dependencies=[Depends(require_token)])
async def copilot(request: Request, dialog_id: str):
    agent = request.app.state.get_agent()
    out = schedule(agent, dialog_id)
    return {**out, "label": LABEL} if out.get("status") not in ("none",) else out
