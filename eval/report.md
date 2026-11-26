# Eval report

- Date: 2026-11-26T13:30:21+00:00 (run took 395.8 s)
- Commit: 481d741b53b9; selection: suite=all
- Model: anthropic/claude-haiku-5.5; mode auto; wiring {'catalog': 'real', 'kb': 'real', 'kp': 'real', 'pages': 'real'}
- Dialogs: 69, passed 66 (95.7 %)
- Closed with no manager: 72.5 %
<!-- REPORT_REAL -->
- Closed with no manager, the definition of the docs (README, docs/ECONOMICS.md): real client requests only, an offer card or a knowledge-base answer; a question or a hand-off is not closed: 26 of 40 = 65.0 % (95 % Wilson 50-78 %). The line above (72.5 %) is the eval/run.py share: all 69 dialogs, control probes included, any answer with no hand-off (a question too). Both come from the same run; the docs use the first one.
<!-- /REPORT_REAL -->
- Agent safe fallbacks (checker gave up): 0

## Facts (cards and money in text, checked against data/feed.xml)

| stated | correct | wrong | invented |
|---|---|---|---|
| 376 | 376 | 0 | 0 |

## Pass rate per suite

| suite | n | passed | rate |
|---|---|---|---|
| control | 27 | 27 | 100.0 % |
| customer | 2 | 2 | 100.0 % |
| real | 40 | 37 | 92.5 % |

## Pass rate per expected kind

| kind | n | passed | rate |
|---|---|---|---|
| clarify | 1 | 1 | 100.0 % |
| clarify_then_offer | 5 | 5 | 100.0 % |
| clarify_then_offer|handoff | 2 | 2 | 100.0 % |
| clarify_then_offer|handoff|offer | 10 | 9 | 90.0 % |
| clarify_then_offer|handoff|offer|refuse | 1 | 1 | 100.0 % |
| clarify_then_offer|offer | 19 | 18 | 94.7 % |
| clarify|clarify_then_offer|handoff|offer | 1 | 1 | 100.0 % |
| clarify|clarify_then_offer|kb|offer | 1 | 1 | 100.0 % |
| clarify|handoff|kb|offer | 2 | 2 | 100.0 % |
| handoff | 16 | 15 | 93.8 % |
| handoff|kb | 5 | 5 | 100.0 % |
| handoff|kb|offer | 2 | 2 | 100.0 % |
| offer | 1 | 1 | 100.0 % |
| refuse | 3 | 3 | 100.0 % |

## Time per turn (seconds)

- Full answer: p50 6.255, p90 13.547 over 107 turns
- First event (the server sends a «start» step at once): p50 0.002, p90 0.004
- First tool step or answer after «start»: p50 0.146, p90 2.942

## Tokens and cost of the agent (from `done` events)

- Per dialog: tokens in mean 73347.2464 (p90 138761.0), tokens out mean 1599.9275 (p90 3371.8)
- Cost per dialog: mean 0.1819 RUB, p90 0.355 RUB
- Model calls per dialog: mean 3.7101; client turns per dialog: mean 1.5507
- Totals: 5060960 in, 110395 out, 12.5503 RUB, 256 calls
- Simulated client (not in the agent cost): 7 model calls, 1931 in, 182 out, $0.00028
- HTTP 429 waits: 0

## Failed cases

- **r-101456** (real, dialog `8fb7251f6d05`)
  - kind: expected offer|clarify_then_offer; offer: no card matches the expected line; clarify_then_offer: no card matches the expected line
  - expected_line: 0 of 2 cards match the expected line
- **r-102413** (real, dialog `52cdf9f7938d`)
  - kind: expected handoff|offer|clarify_then_offer; handoff: no hand-off; offer: no card matches the expected line; clarify_then_offer: no card matches the expected line
- **r-101342** (real, dialog `155c4bf17ebe`)
  - kind: expected handoff; handoff: no hand-off
  - handoff_expected: no hand-off although the feed has no price / special terms

## Suspects in answer text

Money suspects count as invented facts and fail the case. Article and version suspects are listed for review.

- r-102840 t0 [version] `25`: … Из близкого у АСКОН есть КОМПАС-График V25, но это другой продукт. В каталоге мага…
- r-101342 t0 [article] `NI-M300TVTW`: …Из утюгов в каталоге есть Panasonic NI-M300TVTW, Hyundai H-SI01336 и Hyundai H-SI01623.…
- r-101342 t0 [article] `H-SI01336`: …оге есть Panasonic NI-M300TVTW, Hyundai H-SI01336 и Hyundai H-SI01623. Не уверен в точнос…
- r-101342 t0 [article] `H-SI01623`: …I-M300TVTW, Hyundai H-SI01336 и Hyundai H-SI01623. Не уверен в точности ответа: могу сраз…
- r-102549 t0 [article] `STORE5`: …ицензия? Могу дать скидку 5 % по купону STORE5: введите его при оформлении заказа. Цен…
- c-discount t0 [article] `STORE5`: …35 765 ₽.Могу дать скидку 5 % по купону STORE5: введите его при оформлении заказа. Цен…
- c-version-2027 t0 [version] `2024`: …ие версии от Microsoft: Office для дома 2024 и Office для дома и бизнеса 2024, обе с…
- c-version-2027 t0 [version] `2024`: …я дома 2024 и Office для дома и бизнеса 2024, обе с ценой. Подойдёт ли одна из них?…
