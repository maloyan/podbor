"""Manager tools: the CSV export of the dialog log and the «Проблемные диалоги» improvement loop.

- GET /api/manager/export.csv: one row per message (client text masked; every text passes the PII mask), with the
  dialog outcome, the reason code, the times, the path, the model calls and the cost of the agent turn.
- GET /api/manager/problems: dialogs that match code rules, each with the rule that fired.
- POST /api/manager/problems/{id}/eval-case: a case stub (the client messages of the dialog, masked, as a YAML case
  with empty expectations) into var/eval_candidates/ (env EVAL_CANDIDATES_DIR), NOT into eval/cases/: an engineer
  finishes it.
"""
from __future__ import annotations

import csv
import io
import os
import re
import time
from pathlib import Path
from typing import Any

import yaml
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response

from app.api import opsdb
from app.api.manager import LOW_CODES, require_token

router = APIRouter(prefix="/api/manager")

COMPLAINT_WORD_RE = re.compile(r"жалоб|безобраз|ужасн|отвратит|возмут|издева|бесполезн|не\s+помог|не\s+то\b|"
                               r"верните\s+деньги|обман|кошмар|бред|тупо|глуп", re.IGNORECASE)
RULES = {
    "operator_after_answer": "клиент позвал оператора после ответа агента",
    "degraded": "ответ без модели (модель недоступна)",
    "repaired": "ответ исправлялся проверкой 2+ раза",
    "low_handoff": "передача менеджеру с низкой уверенностью",
    "repeat": "клиент повторил тот же вопрос",
    "complaint": "в сообщении клиента слово недовольства",
    "not_helpful": "клиент отметил: не помог",
    "absence_answer": "ответ «нет в каталоге»",
    "empty_why": "пустая строка «почему подходит»",
}
# wave 16 (R06 item 6): a false «нет в каталоге» and a card with no reason were invisible in the filter
ABSENCE_RE = re.compile(r"нет\s+в\s+(?:нашем\s+)?каталоге|в\s+(?:нашем\s+)?каталоге\s+(?:магазина\s+)?нет|"
                        r"такого\s+продукта[^.]{0,40}нет|нет\s+в\s+(?:прайс-)?фиде", re.IGNORECASE)


def _card_without_why(meta: dict) -> str | None:
    """The offer id of the first shown card whose «почему подходит» line is empty, or None."""
    for c in ((meta.get("rendered") or {}).get("cards") or []):
        if isinstance(c, dict) and "why" in c and not str(c.get("why") or "").strip():
            return str(c.get("offer_id") or c.get("id") or "")
    return None


def _masked(m: dict) -> str:
    from app.agent.pii import mask_pii  # noqa: PLC0415
    return mask_pii(m.get("masked") or m.get("content") or "")


def _norm(t: str) -> str:
    return " ".join(re.findall(r"[a-zа-яё0-9]+", (t or "").lower()))


def rules_for(st: Any, d: dict) -> list[dict]:
    """The code rules that fire on one dialog (row of list_dialogs)."""
    msgs = st.messages(d["id"])
    fired: list[dict] = []
    answered = False
    for m in msgs:
        meta = m.get("meta") or {}
        if m["role"] == "assistant":
            if meta.get("operator_request") and answered:
                fired.append({"code": "operator_after_answer", "detail": "кнопка" if meta["operator_request"] ==
                              "button" else "словами"})
            elif not meta.get("handoff"):
                answered = True
            if meta.get("degraded") or meta.get("path") == "degraded":
                fired.append({"code": "degraded", "detail": ""})
            if int(meta.get("repaired") or 0) >= 2:
                fired.append({"code": "repaired", "detail": f"{meta.get('repaired')} раза"})
            ab = ABSENCE_RE.search(m.get("content") or "")
            if ab:
                fired.append({"code": "absence_answer", "detail": ab.group(0)})
            nowhy = _card_without_why(meta)
            if nowhy is not None:
                fired.append({"code": "empty_why", "detail": nowhy})
    if d.get("status") == "handoff" and (d.get("confidence") == "low" or d.get("handoff_code") in LOW_CODES):
        fired.append({"code": "low_handoff", "detail": d.get("handoff_code") or ""})
    users = [_masked(m) for m in msgs if m["role"] == "user"]
    seen: dict[str, int] = {}
    for t in users:
        k = _norm(t)
        if len(k) >= 8:
            seen[k] = seen.get(k, 0) + 1
    rep = [k for k, n in seen.items() if n >= 2]
    if rep:
        fired.append({"code": "repeat", "detail": f"«{rep[0][:80]}»"})
    bad = next((t for t in users if COMPLAINT_WORD_RE.search(t)), None)
    if bad:
        fired.append({"code": "complaint", "detail": COMPLAINT_WORD_RE.search(bad).group(0)})
    try:  # the client pressed «Не помог» under an answer (app/api/client_events.py)
        if opsdb.rows(st, "SELECT 1 AS x FROM msg_feedback WHERE dialog_id=? AND helpful=0 LIMIT 1", (d["id"],)):
            fired.append({"code": "not_helpful", "detail": ""})
    except Exception:  # noqa: BLE001  a store with no feedback table (fakes)
        pass
    out, codes = [], set()
    for f in fired:  # one line per rule
        if f["code"] not in codes:
            codes.add(f["code"])
            out.append({**f, "label": RULES[f["code"]]})
    return out


def problems(st: Any, limit: int = 300) -> list[dict]:
    out = []
    for d in st.list_dialogs(limit=limit):
        if not d.get("turns") and d.get("status") != "handoff":
            continue
        fired = rules_for(st, d)
        if not fired:
            continue
        users = [_masked(m) for m in st.messages(d["id"]) if m["role"] == "user"]
        out.append({"dialog_id": d["id"], "updated": d.get("updated"), "status": d.get("status"),
                    "handoff_code": d.get("handoff_code"), "confidence": d.get("confidence"), "rules": fired,
                    "question": (users[0] if users else "")[:200]})
    return out


def cases_dir() -> Path:
    return Path(os.getenv("EVAL_CANDIDATES_DIR", "var/eval_candidates"))


def case_stub(st: Any, dialog_id: str, rules: list[dict]) -> dict:
    d = st.get(dialog_id) or {}
    users = [_masked(m) for m in st.messages(dialog_id) if m["role"] == "user"]
    case: dict = {"id": f"cand-{dialog_id[:10]}", "page_url": d.get("page_url") or "https://store.softline.ru/",
                  "first": users[0] if users else "", "persona": {}, "expect": {},
                  "why": "Проблемный диалог: " + "; ".join(r["label"] for r in rules) + ". Допишите ожидания."}
    if len(users) > 1:
        case["script"] = [{"say": t} for t in users[1:]]
    case["tag"] = "candidate"
    return case


def write_case(st: Any, dialog_id: str) -> Path:
    d = st.get(dialog_id)
    if not d:
        raise HTTPException(404, "нет диалога")
    rules = rules_for(st, {**d, "id": dialog_id})
    case = case_stub(st, dialog_id, rules or [{"label": "отмечен менеджером"}])
    folder = cases_dir()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{case['id']}.yaml"
    head = f"# Кандидат в проверочный набор из диалога {dialog_id}, {opsdb.msk_text(time.time())} МСК.\n" \
           "# Текст клиента замаскирован. Допишите expect и перенесите в eval/cases/ после проверки.\n"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(head + yaml.safe_dump([case], allow_unicode=True, sort_keys=False), encoding="utf-8")
    os.replace(tmp, path)
    return path


@router.get("/problems", dependencies=[Depends(require_token)])
def get_problems(request: Request):
    st = request.app.state.get_agent().store
    folder = cases_dir()
    done = {p.stem for p in folder.glob("cand-*.yaml")} if folder.exists() else set()
    from app.api.archive_dialogs import visible  # noqa: PLC0415
    items = visible(st, problems(st), "dialog_id")
    for it in items:
        it["in_eval"] = f"cand-{it['dialog_id'][:10]}" in done
    return {"items": items, "rules": RULES, "now": time.time()}


@router.post("/problems/{dialog_id}/eval-case", dependencies=[Depends(require_token)])
def post_eval_case(request: Request, dialog_id: str):
    st = request.app.state.get_agent().store
    path = write_case(st, dialog_id)
    return {"ok": True, "file": str(path), "name": path.name}


# ---------------------------------------------------------------- CSV export
CSV_HEAD = ["dialog_id", "time_msk", "role", "text", "dialog_status", "dialog_outcome", "handoff_code", "message_outcome",
            "path", "confidence", "model_calls", "tokens_in", "tokens_out", "cost_rub", "answer_ms", "reviewed", "contour", "archived"]


def export_rows(st: Any) -> list[list]:
    from app.agent.pii import mask_pii  # noqa: PLC0415
    costs = opsdb.rows(st, "SELECT dialog_id, ts, ms, calls, tokens_in, tokens_out, cost_rub FROM turn_costs "
                           "WHERE path IS NULL OR path != 'copilot' ORDER BY ts")
    by_dialog: dict[str, list[dict]] = {}
    for c in costs:
        by_dialog.setdefault(c["dialog_id"], []).append(c)
    from app.api.archive_dialogs import archived  # noqa: PLC0415
    hidden = archived(st)
    contour_of = {r["dialog_id"]: r["contour"] for r in opsdb.rows(st, "SELECT dialog_id, contour FROM dialog_contour")}
    out = []
    for d in sorted(st.list_dialogs(limit=100000), key=lambda r: r.get("created") or 0):
        full = st.get(d["id"]) or {}
        pool = list(by_dialog.get(d["id"], []))
        for m in st.messages(d["id"]):
            meta = m.get("meta") or {}
            text = _masked(m) if m["role"] == "user" else mask_pii(m.get("content") or "")
            cost: dict = {}
            if m["role"] == "assistant" and pool:
                near = min(pool, key=lambda c: abs((c["ts"] or 0) - (m["ts"] or 0)))
                if abs((near["ts"] or 0) - (m["ts"] or 0)) < 30:
                    cost = near
                    pool.remove(near)
            tu = (meta.get("rendered") or {}).get("turn_usage") or {}
            out.append([d["id"], opsdb.msk_text(m["ts"] or 0), m["role"], " ".join(text.split()),
                        d.get("status") or "", full.get("outcome") or "", d.get("handoff_code") or "",
                        meta.get("outcome") or "", meta.get("path") or "", meta.get("confidence") or "",
                        cost.get("calls", meta.get("calls", "")), cost.get("tokens_in", ""), cost.get("tokens_out", ""),
                        round(float(cost["cost_rub"]), 5) if cost.get("cost_rub") is not None else "",
                        cost.get("ms", tu.get("ms", "")), (meta.get("review") or {}).get("outcome", ""),
                        contour_of.get(d["id"], ""), 1 if d["id"] in hidden else 0])
    return out


def to_csv(rows: list[list]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(CSV_HEAD)
    w.writerows(rows)
    return "﻿" + buf.getvalue()  # BOM: Excel opens the Cyrillic text as UTF-8


@router.get("/export.csv", dependencies=[Depends(require_token)])
def export_csv(request: Request):
    st = request.app.state.get_agent().store
    name = time.strftime("podbor_dialogs_%Y%m%d_%H%M.csv")
    return Response(to_csv(export_rows(st)), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})
