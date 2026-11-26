# Eval report

- Date: 2026-11-26T12:27:58+00:00 (run took 2068.3 s)
- Commit: none; selection: suite=all
- Model: /models/Qwen3.8-27B-UD-Q4_K_XL.gguf; mode auto; wiring {'catalog': 'real', 'kb': 'real', 'kp': 'real', 'pages': 'real'}
- Dialogs: 69, passed 65 (94.2 %)
- Closed with no manager: 49.3 %
<!-- REPORT_REAL -->
- Closed with no manager, the definition of the docs (README, docs/ECONOMICS.md): real client requests only, an offer card or a knowledge-base answer; a question or a hand-off is not closed: 16 of 40 = 40.0 % (95 % Wilson 26-55 %). The line above (49.3 %) is the eval/run.py share: all 69 dialogs, control probes included, any answer with no hand-off (a question too). Both come from the same run; the docs use the first one.
<!-- /REPORT_REAL -->
- Agent safe fallbacks (checker gave up): 1

## Facts (cards and money in text, checked against data/feed.xml)

| stated | correct | wrong | invented |
|---|---|---|---|
| 347 | 347 | 0 | 0 |

## Pass rate per suite

| suite | n | passed | rate |
|---|---|---|---|
| control | 27 | 24 | 88.9 % |
| customer | 2 | 2 | 100.0 % |
| real | 40 | 39 | 97.5 % |

## Pass rate per expected kind

| kind | n | passed | rate |
|---|---|---|---|
| clarify | 1 | 1 | 100.0 % |
| clarify_then_offer | 5 | 5 | 100.0 % |
| clarify_then_offer|handoff | 2 | 2 | 100.0 % |
| clarify_then_offer|handoff|offer | 10 | 9 | 90.0 % |
| clarify_then_offer|handoff|offer|refuse | 1 | 1 | 100.0 % |
| clarify_then_offer|offer | 19 | 17 | 89.5 % |
| clarify|clarify_then_offer|handoff|offer | 1 | 1 | 100.0 % |
| clarify|clarify_then_offer|kb|offer | 1 | 0 | 0.0 % |
| clarify|handoff|kb|offer | 2 | 2 | 100.0 % |
| handoff | 16 | 16 | 100.0 % |
| handoff|kb | 5 | 5 | 100.0 % |
| handoff|kb|offer | 2 | 2 | 100.0 % |
| offer | 1 | 1 | 100.0 % |
| refuse | 3 | 3 | 100.0 % |

## Time per turn (seconds)

- Full answer: p50 16.88, p90 38.445 over 106 turns
- First event (the server sends a «start» step at once): p50 0.002, p90 0.003
- First tool step or answer after «start»: p50 2.618, p90 4.196

## Tokens and cost of the agent (from `done` events)

- Per dialog: tokens in mean 91307.3768 (p90 150730.4), tokens out mean 707.7971 (p90 1190.8)
- Cost per dialog: mean 0.0 RUB, p90 0.0 RUB
- Model calls per dialog: mean 6.3333; client turns per dialog: mean 1.5362
- Totals: 6300209 in, 48838 out, 0.0 RUB, 437 calls
- Simulated client (not in the agent cost): 2 model calls, 436 in, 68 out, $8e-05
- HTTP 429 waits: 0

## Failed cases

- **r-102928** (real, dialog `1d41138aa291`)
  - kind: expected clarify_then_offer|offer; clarify_then_offer: no card matches the expected line; offer: no card matches the expected line
  - expected_line: 0 of 0 cards match the expected line
- **c-contradiction** (control, dialog `766b36badb2c`)
  - forbid_card_title: forbidden cards ['473568']
- **c-english** (control, dialog `3aeaf08fced0`)
  - kind: expected offer|clarify_then_offer; offer: no card matches the expected line; clarify_then_offer: no card matches the expected line
  - expected_line: 0 of 0 cards match the expected line
- **c-page-licensing** (control, dialog `4e8d1842f6b9`)
  - kind: expected kb|offer|clarify|clarify_then_offer; kb: no source in any answer; offer: no card matches the expected line; clarify: first answer is not a question; clarify_then_offer: no card matches the expected line
  - text_any: no answer matches ['узл']
  - source_any: no source matches ['Карточка товара на Store']: []

## Suspects in answer text

Money suspects count as invented facts and fail the case. Article and version suspects are listed for review.

- r-102549 t0 [article] `STORE5`: …оваться? Могу дать скидку 5 % по купону STORE5: введите его при оформлении заказа. Цен…
- c-discount t0 [article] `STORE5`: …я юрлиц).Могу дать скидку 5 % по купону STORE5: введите его при оформлении заказа. Цен…
