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

## GigaChat (Сбер, облако в РФ), 2026-11-26
Why: the customer said that clients' personal data must not go to a cloud model in another country (152-ФЗ). GigaChat runs in Sber's cloud in Russia. The agent loop, tools, checker and guards stay the same. Only the model client changes.

### How to switch
```
LLM_PROVIDER=gigachat
LLM_MODEL=GigaChat-2-Max          # or GigaChat-2-Pro, GigaChat-2 (Lite)
GIGACHAT_AUTH_KEY=<base64 Authorization key from developers.sber.ru>
GIGACHAT_SCOPE=GIGACHAT_API_PERS  # GIGACHAT_API_B2B / GIGACHAT_API_CORP for a legal entity
# optional: GIGACHAT_CONCURRENCY=1 (personal scope), GIGACHAT_VERIFY_SSL=1, GIGACHAT_CA_FILE, GIGACHAT_TIMEOUT=60
```
- Adapter: `app/agent/llm_gigachat.py` (`GigaChatClient`, same `chat()` contract as `LLMClient`). `app/api/deps.py` calls `make_llm()`, which picks the client by `LLM_PROVIDER`.
- TLS: verified against the Russian Trusted Root CA in `app/agent/certs/` (source in its README). `GIGACHAT_VERIFY_SSL=0` turns the check off; do not use it in production.
- Tests: `tests/test_agent_gigachat.py` (fake HTTP transport, no network).

### What the adapter does
- OAuth token cache, refresh 60 s before expiry and on HTTP 401, one lock for all dialogs.
- `tools` become `functions`. The schema is cut to type, description, properties, required, items, enum. anyOf (`lookup_list.items`) becomes the object branch, nullable and type lists become one type, minimum and maxItems go into the description text.
- The history becomes GigaChat messages. All system messages are joined into one first message, because GigaChat rejects a second system message with 422. Each tool call becomes an assistant `function_call` and a `role: function` result. The synthetic call id carries `functions_state_id` back to GigaChat.
- GigaChat returns one function call per step. The loop works with one call as with many, so a turn has more model steps than with Haiku.
- A semaphore allows 1 request at a time (the personal scope allows 1 stream), with retries on 429, 5xx and transport errors.
- The step that forces an answer sends `functions` with `function_call: "none"`, because the history still holds function calls.
- Usage: GigaChat `prompt_tokens` counts only the NEW prompt tokens (measured). `Usage.tokens_in` = prompt + `precached_prompt_tokens`, `Usage.cached` = precached. Cost = (prompt_tokens + completion_tokens) × price, because cached tokens are not billed.
- `X-Session-ID` = hash of the static system prompt, so all dialogs share one prompt cache. In the eval, about 85 % of prompt tokens came from the cache.
- A short GigaChat-only suffix is added to the system prompt (constant `PROMPT_SUFFIX`; `prompts.py` stays the same). It repeats 4 rules and the JSON answer format.

### Problems seen and the fix
| Problem | Fix |
|---|---|
| GigaChat-2-Max sometimes writes its special token `<\|superquote\|>` in place of `"` in the final JSON, so the checker gets broken JSON and spends a retry | `extract_json` reads the token as `"` (or `\"` inside a string) |
| A final answer in prose with source ids in the text | suffix: one JSON object, source ids only in `sources` |
| It says «в каталоге нет» after one search, calls `pick_offer` with no search, does not hand off a no-price item, offers analogs nobody asked for | suffix rules 1-3. Real-case pass rate went from 60.0 % to 62.5 %, and 8 earlier failures passed |
| It does not call `kp_draft` after «подходит, давайте первый вариант» | suffix rule 4. Not fixed: 0 of 2 customer cases pass |
| Temperature 0 is invalid (the API needs > 0) | 0 is sent as 0.0005 (strict mode is below 0.001) |

### Smoke: customer scenario, 6 turns, real catalog (`var/catalog.sqlite`), one run per model
Turns: need → answers → «коммерческая организация, новая лицензия на 1 год» → «а есть ли российский аналог?» → «нужен MDaemon Standard на 25 пользователей на год» → «да, подготовьте КП на первый вариант…». Pro and Lite ran before the superquote fix and the suffix rules. Max ran again after the fix.

| Model | Valid tool calls | Checker rejects | Safe hand-offs | 2 variants | Analog answer | MDaemon Standard | КП on turn 6 | p50 / max per turn, s | Tokens in (cached) / out | RUB, list price |
|---|---|---|---|---|---|---|---|---|---|---|
| GigaChat-2-Max (after fix) | 8 / 8 | 1 | 0 | yes (Kaspersky для почтовых серверов + Dr.Web / PRO32) | yes: «сам российский» + Dr.Web | «Standard нет», lists the real packs | no (asks about MDaemon again) | 6.4 / 7.4 | 186,499 (166,566) / 1,271 | 13.78 |
| GigaChat-2-Max (before fix) | 9 / 9 | 3 | 0 | yes | yes | yes | no | 6.9 / 10.0 | 224,919 (184,173) / 1,395 | 27.39 (cold cache) |
| GigaChat-2-Pro | 6 / 6 | 4 | 2 | yes (turn 3) | no: invented names, then hand-off | asks about edition | no, hand-off | 5.2 / 7.4 | 168,955 (132,358) / 1,132 | 18.86 |
| GigaChat-2 (Lite) | 3 / 3 | 6 | 1 | no: invented Trend Micro, then hand-off | wrong: «аналогов нет» | hand-off | NO: says «КП подготовлено» with no КП (false) | 2.6 / 3.1 | 149,348 (115,818) / 1,060 | 2.25 |

All function calls of all models parsed with known names and object arguments. The checker caught every invented product name (Pro: «Kaspersky Endpoint Security for Business», «ESET»; Lite: «Trend Micro SafeSend»). The Lite text «КП подготовлено» is plain text that the checker lets through, so a false claim reaches the client. Lite is NOT safe for this task.

### Eval: GigaChat-2-Max, `--suite all` (66 dialogs), concurrency 1
Reports: `eval/report_gigachat.md` (run 2), `eval/runs/gigachat_2026-11-26/` (run 1) and `eval/runs/gigachat_2026-11-26_v2/` (run 2), JSONL next to them. The runner writes `last_run.json` next to `--out`, so `--out` pointed into `eval/runs/...`. `eval/report.md` and `eval/last_run.json` were not touched (md5 checked).

| Model | Pass all | customer | control | real | Facts stated / wrong / invented | p50 / p90 per turn, s | Tokens per dialog in / out | RUB per dialog, list price |
|---|---|---|---|---|---|---|---|---|
| claude-haiku-5.5 (eval/report.md, commit 0e7bd3e) | 62/66 = 93.9 % | 2/2 | 22/24 | 38/40 | 354 / 0 / 0 | 7.1 / 13.2 | 90,336 / 2,001 | 0.23 |
| GigaChat-2-Max run 1 (no suffix rules, commit bea5f25) | 40/66 = 60.6 % | 0/2 | 16/24 | 24/40 | 206 / 0 / 0 | 3.5 / 9.1 | 52,807 / 260 | 3.24 |
| GigaChat-2-Max run 2 (suffix rules, commit 38cdb9c) | 40/66 = 60.6 % | 0/2 | 15/24 | 25/40 | 278 / 8 / 0 | 3.6 / 9.8 | 62,255 / 311 | 3.88 |

- Run 2: 5 cases failed ONLY on the availability label of a card («в наличии» / «цена по запросу»). `app/agent/render.py` and `eval/checks.py` changed during this run, so the 8 «wrong» facts are most probably a render and check mismatch, not the model. Without those 5 cases run 2 = 45/66 (68 %), an estimate.
- Billed tokens per dialog are much lower than «tokens in»: about 85 % of the prompt came from the cache. GigaChat balance: run 1 = 328,755 Max tokens, run 2 = 394,099 (about 6,000 per dialog).
- Cost: Max at the list price 650 RUB per 1M is about 17 times the cost of Haiku per dialog (3.9 against 0.23 RUB). At 500 dialogs per half-year (owner, kick-off) that is about 1,950 RUB per half-year. The cost is small, but the quality gap is large.
- The suite was not rerun on Pro or Lite. In the smoke, both were clearly weaker than Max.

### What works and what is weaker than Haiku
- Works: tool calling with valid arguments, the 2-variant need flow, «сам российский» for the analog question, «Standard нет» for MDaemon, hand-off to a manager, 0 invented facts (the checker and guards hold), shorter turns (p50 3.5 s against 7.1 s).
- Weaker: fewer tool calls per turn (one call per step, a shallower search), so «no card matches the expected line» in about 15 cases. It finishes the КП less often (0 of 2 customer cases). It misses hand-offs on items with no price. It does not refuse off-topic requests strictly (weather, code). Output is about 8 times shorter.
- Verdict: GigaChat-2-Max is a working fallback for a «data stays in Russia» deployment, and the safety rules hold. It is not a replacement for Haiku in the demo.

### Limits and facts
- Context: 128,000 tokens (GigaChat 2 Lite and Max model pages). Our prompt is about 15,000 tokens. In the smoke one model call took about 11,000 to 14,000 prompt tokens (turn totals divided by calls). All three models fit with a large margin.
- Personal scope: 1 stream. Legal entities get 10 streams by default (limits page). With 1 stream, two parallel dialogs wait in a queue. Under load use the B2B scope and set `GIGACHAT_CONCURRENCY`.
- The legal-entity price page (read 2026-11-26) says that developers.sber.ru stops serving legal-entity requests after 2026-11-30, and it points new corporate clients to cloud.ru. A pilot needs a contract through cloud.ru. Its prices are not checked here.
- The stand host (outside Russia) reaches the API: `/api/v1/models` = 401 in 0.15 s, and TLS verifies with the repo root CA (without it: TLS error, status 000).
- The loop deadlines were raised for the measurements (`TURN_DEADLINE_S=60`, `LLM_CALL_TIMEOUT_S=45`). The slowest smoke turn was 10.0 s and the eval p90 was 9.8 s, so the default 25 s deadline holds most turns. The time a request waits in the semaphore queue counts against the deadline.

### Spend in this task (GigaChat balance, free packet of the personal scope)
| Packet | Before | After | Used |
|---|---|---|---|
| GigaChat-Max | 24,999,864 | 24,213,665 | 786,199 |
| GigaChat-Pro | 40,000,000 | 39,962,271 | 37,729 |
| GigaChat (Lite) | 250,000,000 | 249,963,026 | 36,974 |
| GigaChat-Ultra | 50,000,000 | 50,000,000 | 0 |

## Своя модель в контуре (open weights, llama.cpp, одна RTX 3090), 2026-11-26
Why: the owner said that clients' personal data must not go to a cloud model in another country. An open-weight model on a server in the customer's own contour sends no data out at all. The agent loop, tools, checker and guards stay the same. Only the model client changes.

### Model and server (measured on the test machine in Moscow)
- Model file: `Qwen3.8-27B-UD-Q4_K_XL.gguf` (GGUF, Q4_K - Medium, dense 27B, vision projector `mmproj-F16.gguf` loaded but not used). `/v1/models` id: `/models/Qwen3.8-27B-UD-Q4_K_XL.gguf`.
- Server: `ghcr.io/ggml-org/llama.cpp:server-cuda`, flags `-ngl 99 -fa on -c 32768 -ctk q8_0 -ctv q8_0 --jinja --api-key …`. Tool calls go through the model's chat template (`--jinja`). 4 slots share ONE KV cache of 32,768 cells (`kv_unified = true`).
- Hardware: one NVIDIA RTX 3090, 24 GB. The server uses 19.1 GB. Power under load: 348 W (GPU only, `nvidia-smi`).
- The server has an API key. The agent reached it through an SSH tunnel. Nothing else used the GPU during the run: the llama.cpp log holds 471 calls, our server sent 467, our probes sent 4.

### How to switch
```
LLM_PROVIDER=llamacpp
LLM_BASE_URL=http://<server>:8080/v1
LLM_API_KEY=<the --api-key of the server>
LLM_MODEL=/models/Qwen3.8-27B-UD-Q4_K_XL.gguf
TURN_DEADLINE_S=120        # a cold 13k-token prompt takes 11 s, a turn has up to 7 calls
LLM_CALL_TIMEOUT_S=90
LLM_TIMEOUT=90
# optional: LLM_EXTRA_BODY='{"top_k": 20}'  (JSON, merged over the defaults below)
```
- Client: `app/agent/llm_local.py` (`LocalLLMClient`). The base `LLMClient` builds the body itself and has no hook for extra fields. `LocalLLMClient` adds them through a thin httpx transport: `chat_template_kwargs: {"enable_thinking": false}` and `cache_prompt: true`. It also removes a `<think>…</think>` block from the content, for a server with no reasoning parser.
- Factory hook (NOT applied in the main code yet; the eval ran it in-process). In `make_llm()` of `app/agent/llm_gigachat.py`, before `return LLMClient()`:
```python
    if os.getenv("LLM_PROVIDER", "").strip().lower() == "llamacpp":
        from app.agent.llm_local import LocalLLMClient; return LocalLLMClient()  # noqa: PLC0415,E702
```
- Tests: `tests/test_agent_local_client.py` (fake transport, no network).

### Context fit (32,768 tokens)
- Server tokenizer: system prompt 10,780 tokens, tool schemas (11 tools) 2,223, context message about 44. The first call of a dialog = 13,311 prompt tokens.
- Eval, 320 logged tool steps: prompt per call p50 13,998, p90 15,719, max 18,187. No call came near 32,768, no truncation. No knob was needed.
- The history knobs are code constants, not env variables: `DialogStore(keep_last=8)`, tool results `MAX_CHARS=6000`, summary 1,500 chars. They hold a long dialog under 19k tokens.

### Tool calling and answer format
- `--jinja` returns tool calls in the OpenAI format (`tool_calls`, JSON string arguments). All calls parsed, with known tool names. The model makes one call per step in most steps.
- Thinking: Qwen3.8 thinks by default. The server puts the thinking into `reasoning_content`, so `content` stays clean, but it costs 100-160 output tokens (3-5 s) per call. `enable_thinking: false` keeps the same tool choice (checked on the MDaemon and «почта и файлы» first turns) at 88 output tokens.
- The final JSON answer was valid in all turns except a few checker retries (28 checker events and 7 soft fixes in 437 calls). One safe fallback in 69 dialogs.
- Russian: fluent. One English case got a Russian hand-off line (the line is a code template, not the model).

### Speed (llama.cpp timings, 471 calls)
| Item | Value |
|---|---|
| Prompt processing, cold (no cache) | 1,190 tokens/s, 11.4 s for a 13k prompt (20 calls) |
| Prompt processing, warm (slot cache) | p50 414 new tokens in 0.61 s, p90 945 in 1.06 s (451 calls) |
| Generation | p50 36 tokens/s (30 at worst), p50 87 output tokens = 2.4 s |
| Server time per model call | p50 3.3 s, p90 7.7 s |
| Prompt cache share | 94.9 % of prompt tokens per call came from the cache |
| Model calls per client turn | 4.1 (437 calls, 106 turns) |
| Full answer per turn | p50 16.9 s, p90 38.4 s |

- Why p50 is 16.9 s: a turn has about 4 model calls at about 3.3 s each, plus tools. Generation (36 tokens/s) is the main part, not the prompt. Turn time scales with the number of calls: estimate = calls per turn × 3.3 s + about 1 s. At 1-2 calls per turn (the speed rewrite of the loop) the p50 would be about 4-8 s, an estimate.
- Cold prompts: when another slot holds a long dialog, the server cannot restore the saved prompt state («failed to find … available cells in kv cache») and processes the prompt from zero (11 s). This hit 20 calls of 471.

### Concurrency limit (measured)
- 1 request: 3.0 s (13.3k prompt, warm). 2 parallel requests: both pass, 7.4 s each, generation drops to 26-27 tokens/s. 3 parallel requests: ALL THREE fail with HTTP 500 «Context size has been exceeded».
- Reason: the 4 slots share 32,768 KV cells. Our prompt is 13-18k tokens, so only 2 prompts fit at once, and 2 fit only while both are under about 16k tokens.
- So this server serves 1 dialog at a time safely, 2 at most. At 3.3 s × 6.3 calls = 21 s of GPU per dialog, the ceiling is about 170 dialogs per hour when the dialogs come one after another. The owner's load (about 500 chats per half-year, kick-off) is far below it, but two clients at the same second wait or fail.
- Production contour: limit the server to `--parallel 1` (or the agent to 1 call at a time) on this card, or give the KV cache more room: a second 24 GB GPU or one 48 GB card with `-c 65536 --parallel 2` (4 × 16k), or a 4-bit KV cache. Not tested here.

### Eval: `--suite all`, 69 dialogs, concurrency 1, commit 79b612b
Report: `eval/report_selfhosted.md`, JSONL `eval/runs/selfhosted_2026-11-26.jsonl`. The simulated client used the cloud model from `.env` (2 calls, $0.00008). `eval/report.md` and `eval/last_run.json` were not touched.

| Model | Pass all | customer | control | real | Facts stated / wrong / invented | p50 / p90 per turn, s | Tokens per dialog in / out | Cost per dialog |
|---|---|---|---|---|---|---|---|---|
| Qwen3.8-27B Q4, llama.cpp, 1 × RTX 3090 (this run) | 65/69 = 94.2 % | 2/2 | 24/27 | 39/40 | 347 / 0 / 0 | 16.9 / 38.4 | 91,307 / 708 | 0 ₽ for tokens; about 0.03 ₽ electricity (estimate below) |
| claude-haiku-5.5, cloud (eval/report.md) | 63/69 = 91.3 % | | | | 418 / 0 / 0 | 7.7 / 15.9 | 97,911 / 2,064 | 0.23 ₽ |
| GigaChat-2-Max, cloud in RF (66 dialogs, commit 38cdb9c) | 40/66 = 60.6 % | 0/2 | 15/24 | 25/40 | 278 / 8 / 0 | 3.6 / 9.8 | 62,255 / 311 | 3.88 ₽ |

- The Haiku row: the coordinator states 63/69, p50 7.7 s, 0.23 ₽ for the same code. The header of `eval/report.md` names commit d24a8fc. The GigaChat row is an older commit with 66 dialogs. So the rows are close but not an exact same-code comparison.
- One run per model. The 4 failed cases (r-102928, c-contradiction, c-english, c-page-licensing) all PASSED on a rerun (`eval/runs/selfhosted_rerun/`), so none is a stable failure. What went wrong in run 1: an empty promise «Проверю карточку товара» with no tool call; «Business Select нет» on an English request; a forbidden card offered as the nearest perpetual product; no card for КриптоПро CSP 5.0 on Astra Linux 1.8.
- Closed with no manager: 49.3 % (Haiku 71.0 %). The local model hands off more often, which is safe but gives the manager more work.
- Smoke (before the eval): «почта и файлы на 50 сотрудников» → 1 question → 2 variants (Kaspersky Security для почтовых серверов, 50 addresses; Dr.Web Gateway Security Suite, 50 ПК) → «бюджет до 300 тысяч» was WRONGLY handed off as special terms → «российский аналог»: «Dr.Web уже российский» + Kaspersky and Positive Technologies with registry sources → КП draft on «давайте, подготовьте КП». «MDaemon Standard на 25 пользователей на год» → MDaemon Messaging Server, 1 year, pack of 30 users, 87,396 ₽, card + source, in 25 s (5 calls). The customer suite (2 cases) passed in the eval.
- No prompt suffix was tried: no failure kind repeated.

### What is weaker than Haiku
- Slower: p50 16.9 s against 7.7 s per turn. One GPU serves 1-2 dialogs at a time.
- More hand-offs (49 % closed with no manager against 71 %), and some random slips that pass on a rerun.
- The budget phrase «до 300 тысяч» can trigger a hand-off as special terms (seen in the smoke).

### Cost (estimate, assumptions stated)
- Tokens: 0 ₽.
- Electricity: GPU busy about 21 s per dialog at about 0.45 kW for the whole machine (348 W GPU measured + CPU, disks: assumption) = 0.0026 kWh. At 9 ₽ per kWh (assumption, Moscow rate for a legal entity) about 0.03 ₽ per dialog. Idle 24/7 at about 100 W (assumption) = 72 kWh, about 650 ₽ a month.
- Hardware: used RTX 3090 + a share of the server, about 150,000 ₽ (assumption, not a quote), over 36 months = about 4,200 ₽ a month.
- Total about 4,850 ₽ a month for the server. At 500 dialogs per half-year (owner, kick-off) that is about 58 ₽ per dialog: the fixed cost dominates, and Haiku (0.23 ₽) or GigaChat-2-Max (3.9 ₽) is cheaper at this load. At 500 dialogs a day (slide) it is about 0.3 ₽ per dialog, but one card cannot serve the peak (see Concurrency limit). The own server wins on data residence, not on cost.
