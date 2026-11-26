# Model choice (2026-11-26)

Choice: **`anthropic/claude-haiku-5.5`** through OpenRouter (`LLM_MODEL` in `.env`).
Fallback with open weights: `qwen/qwen3.7-flash` (the same family runs on vLLM, preset `vllm-qwen`).

## Method
- Script: `uv run python -m app.agent.model_check <model ...>` (file `app/agent/model_check.py`).
- 5 client turns in Russian against the in-memory fake catalog (`tests/fakes.py`), the same agent loop, tools and checker as the product:
  1. «не знаю, что нужно, но хотим защитить почту и файлы на 50 сотрудников»
  2. «почта своя, на нашем сервере, рабочие места на Windows, бюджет средний»
  3. «а есть ли российский аналог?»
  4. «и ещё нужен MDaemon Standard»
  5. «да, подготовьте КП на первый вариант защиты, 50 штук»
- No streaming: «first call» = latency of the first model response; «first answer» = time until the client gets the first answer of turn 1.
- Prices from https://openrouter.ai/api/v1/models on 2026-11-26. RUB at USD_RUB = 80 (assumption; set the ЦБ rate in `.env`).

## Results (one run per model, fake catalog)
| Model | Open weights | Valid tool calls | Checker rejects | Safe hand-offs (failed turns) | 2 variants | КП right | First call, ms | First answer, ms | p50 call, ms | Total, s | Tokens in / out | Cost, RUB |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| anthropic/claude-haiku-5.5 | no | 22 / 22 | 1 | 0 | yes | yes | 1610 | 25077 | 2700 | 66.7 | 122,393 / 11,347 | 1.43 |
| qwen/qwen3.7-flash | yes | 9 / 9 | 3 | 1 | yes | yes | 8078 | 36751 | 6286 | 121.3 | 42,377 / 9,023 | 0.20 |
| openai/gpt-oss-120b | yes | 13 / 13 | 1 | 0 | no | no (КП on MDaemon, not on the protection) | 1488 | 7468 | 945 | 22.0 | 41,161 / 3,630 | 0.24 |
| deepseek/deepseek-v4-flash | yes | 11 / 11 | 6 | 3 | no | no | 2365 | 6369 | 2742 | 38.3 | 45,518 / 2,769 | 0.37 |
| nvidia/nemotron-3.5-lightning:free | yes | 12 / 12 | 5 | 1 | no | no | 2360 | 7259 | 4164 | 83.5 | 72,605 / 12,024 | 0 |
| google/gemma-4-31b-it:free | yes | 0 | - | 5 | - | - | - | - | - | 18.4 | 0 | 0 (all calls HTTP 429, free tier rate-limited upstream) |

Notes:
- All tool calls of all models parsed as valid JSON with known tool names.
- Most checker rejects of qwen, deepseek and nemotron were a plain-text final answer instead of JSON, an empty answer, or a plain Russian word that the first checker version took for a product name. After this run the agent accepts plain text as a text-only answer (all text rules still apply) and the checker ignores plain Russian words. So the reject numbers above overstate the gap. A rerun was not done, to stay inside the budget.
- Haiku is the only model that finished all 5 turns with no safe hand-off, gave 2 variants with reasons, handed off the no-price MDaemon edition by itself, and built the КП on the right item. Its first answer is slow because it calls up to 9 tools in turn 1.
- qwen3.7-flash also gave 2 variants and a correct КП, but it is about 3 times slower (p50 6.3 s per call) and returned 2 empty answers. Its open weights make it the fallback for a closed contour.

## Real catalog check (Haiku, all three real ports wired)
The customer scenario ran through `POST /api/chat` (SSE) on `var/catalog.sqlite`, the real KB and the real КП builder:
- Turn 1: 1 tool call, 1 question with quick replies, 4.2 s, 0.27 RUB.
- Turn 2: 9 tool calls, 2 variants (Kaspersky Security для почтовых серверов + Kaspersky Endpoint Security для бизнеса Расширенный), 22.9 s, 1.44 RUB.
- Turn 3 (Russian analog): find_analogs, 3 Dr.Web lines with sources, 8.9 s, 0.43 RUB.
- Turn 4 (MDaemon Standard): no_match, the agent said there is no «Standard» edition, 7.2 s, 0.57 RUB.
- Turn 5 (КП): 11 tool calls, КП PDF with 2 positions, 16.2 s, 1.19 RUB.
- Whole dialog: about 3.9 RUB with no prompt cache. Since then the static system prompt (rules + 335 categories + need map, about 14k tokens) carries an Anthropic `cache_control` mark; turn 1 dropped from 0.27 to 0.19 RUB. The cost now comes from OpenRouter's reported `usage.cost`.

## Spend in this task
$0.083 of OpenRouter credit (key usage counter after all runs).
