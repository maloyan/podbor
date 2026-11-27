"""What the API adds around one agent turn (app/agent/loop.py stays as it is).

- review mode (app/api/review.py): a draft new message supersedes a waiting draft; a held answer goes to the manager
  and the client gets the pending answer; in review mode the text stream and the early cards are held back;
- the price time line: `price_time` on an answer with a priced card (catalog meta, app/api/catalog_ops.py);
- the cost line: `model` in the `done` event, and `turn_usage` (time, calls, tokens, cost, provider, model) in the
  stored answer, so a restored dialog shows it too;
- the daily budget (app/api/budget.py): the turn cost goes into `turn_costs`;
- the copilot draft (app/api/copilot.py): started after a hand-off answer is stored.
"""
from __future__ import annotations

import logging
from typing import Any, AsyncIterator

from app.api import budget, opsdb, review

log = logging.getLogger("podbor.turn_hooks")


def _priced(ans: dict) -> bool:
    return any(review._priced(c) for c in ans.get("cards") or [])


def _model_name(agent: Any) -> str:
    return str(getattr(getattr(agent, "llm", None), "model", "") or "")


async def wrap(agent: Any, dialog_id: str | None, events: AsyncIterator[Any]) -> AsyncIterator[Any]:
    from app.agent.loop import Event  # noqa: PLC0415
    st = agent.store
    if dialog_id:
        review.supersede(st, dialog_id)
    mode = review.get_mode(st)
    did = dialog_id
    held: dict | None = None
    msg_id: int | None = None
    msg_ts: float | None = None
    handoff = False
    async for ev in events:
        data = ev.data if isinstance(ev.data, dict) else {}
        if ev.type == "step" and data.get("dialog_id"):
            did = data["dialog_id"]
        if mode != "off" and ev.type in ("delta", "token", "cards"):
            continue  # nothing unchecked by the manager reaches the client before the review decision
        if ev.type == "answer" and did:
            ans = dict(data)
            try:
                if _priced(ans):
                    from app.api.catalog_ops import price_time  # noqa: PLC0415
                    pt = price_time()
                    if pt:
                        ans["price_time"] = pt
                reason = review.hold_reason(mode, ans)
                if reason:
                    held = review.hold(st, did, ans, reason)
                    if held is not None:
                        if ans.get("price_time"):
                            held["price_time"] = ans["price_time"]
                            st.set_draft(did, held)
                        users = [m for m in st.messages(did) if m["role"] == "user"]
                        review.notify_draft(agent, did, (users[-1].get("masked") or "") if users else "",
                                            held.get("text") or "")
                        ans = review.pending_answer(ans)
                if held is None:
                    row = opsdb.last_assistant(st, did)
                    if row is not None and (row["content"] or "") == (data.get("text") or ""):
                        msg_id, msg_ts = row["id"], row["ts"]
                        if ans.get("price_time"):
                            meta = row["meta"]
                            meta.setdefault("rendered", {})["price_time"] = ans["price_time"]
                            opsdb.update_meta(st, msg_id, meta)
                handoff = bool(ans.get("handoff"))
            except Exception as e:  # noqa: BLE001  a hook never breaks the client's answer
                log.warning("turn hook (answer) failed dialog=%s: %s", did, e)
            ev = Event("answer", ans)
        elif ev.type == "done":
            out = dict(data)
            did = out.get("dialog_id") or did
            out["model"] = _model_name(agent)
            cinfo: dict = {}
            contours = getattr(agent, "contours", None)
            if contours is not None and (out.get("dialog_id") or did):
                try:
                    cinfo = contours.dialog_info(st, out.get("dialog_id") or did)
                    out.update(cinfo)  # contour, contour_label, contour_model, contour_note
                    out["model"] = cinfo["contour_model"] or out["model"]
                except Exception as e:  # noqa: BLE001
                    log.warning("contour info failed dialog=%s: %s", did, e)
            if msg_ts is not None:
                out["answer_ts"] = msg_ts  # the key of the «помог / не помог» buttons under this answer
            usage = dict(out.get("usage") or {})
            try:
                budget.record(st, did, usage, out.get("ms"), out["model"], out.get("path"))
                tu = {"ms": out.get("ms"), "calls": usage.get("calls"), "tokens_in": usage.get("tokens_in"),
                      "tokens_out": usage.get("tokens_out"), "cost_rub": usage.get("cost_rub"),
                      "provider": usage.get("provider"), "model": out["model"]}
                if cinfo:
                    tu["contour"], tu["contour_label"] = cinfo["contour"], cinfo["contour_label"]
                if held is not None and did:
                    d = st.get(did) or {}
                    if (d.get("draft") or {}).get("review"):
                        st.set_draft(did, {**d["draft"], "turn_usage": tu})
                elif msg_id is not None:
                    row = opsdb.rows(st, "SELECT meta FROM messages WHERE id=?", (msg_id,))
                    if row:
                        import json  # noqa: PLC0415
                        meta = json.loads(row[0]["meta"] or "{}") or {}
                        meta.setdefault("rendered", {})["turn_usage"] = tu
                        opsdb.update_meta(st, msg_id, meta)
                from app.api import copilot  # noqa: PLC0415
                if handoff and did and copilot.eager():
                    copilot.schedule(agent, did)
            except Exception as e:  # noqa: BLE001
                log.warning("turn hook (done) failed dialog=%s: %s", did, e)
            ev = Event("done", out)
        yield ev
