#!/bin/sh
# Local server on the self-hosted Qwen (b450 through the SSH tunnel on 18080).
# Usage: tools/run_qwen.sh [port]   (default 8089)
cd "$(dirname "$0")/.." || exit 1
set -a; . ./.env; set +a
export LLM_PROVIDER=llamacpp LLM_BASE_URL=http://127.0.0.1:18080/v1 LLM_API_KEY="$LLAMACPP_API_KEY"
export LLM_MODEL=/models/Qwen3.8-27B-UD-Q4_K_XL.gguf LLM_CALL_TIMEOUT_S="${LLM_CALL_TIMEOUT_S:-45}" TURN_DEADLINE_S="${TURN_DEADLINE_S:-60}" TURN_MODEL_BUDGET_S="${TURN_MODEL_BUDGET_S:-50}"
export DIALOGS_PATH="${DIALOGS_PATH_OVERRIDE:-var/dialogs_qwen.sqlite}" RATE_LIMIT_PER_MIN=600 RATE_LIMIT_PER_DAY=100000
exec uv run uvicorn app.api.main:app --host 127.0.0.1 --port "${1:-8089}"
