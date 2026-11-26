"""Manager analytics: the replay of the historical client requests (eval/replay.py, docs/REPLAY.md).

GET /api/manager/replay (header X-Manager-Token, like the other manager endpoints) returns eval/replay_summary.json:
numbers, record ids, codes and catalog names only, never the text of a request. REPLAY_SUMMARY_PATH moves the file
(the Docker image has no eval/ folder: copy the file in, or mount it, and set the variable).
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException

from app.api.manager import require_token

router = APIRouter(prefix="/api/manager")
ROOT = Path(__file__).resolve().parents[2]
NO_REPLAY = ("разбора обращений на этом стенде нет: запустите python -m eval.replay и "
             "python -m eval.replay --summarize <run.jsonl> (docs/REPLAY.md)")


def summary_path() -> Path:
    p = Path(os.getenv("REPLAY_SUMMARY_PATH") or "eval/replay_summary.json")
    return p if p.is_absolute() else ROOT / p


@router.get("/replay", dependencies=[Depends(require_token)])
def replay():
    p = summary_path()
    if not p.is_file():
        raise HTTPException(404, NO_REPLAY)
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise HTTPException(500, f"файл разбора обращений не читается: {type(e).__name__}") from e
