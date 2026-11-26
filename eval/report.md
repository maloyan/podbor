# Eval report

- Date: 2026-11-26T12:01:27+00:00 (run took 454.0 s)
- Commit: d24a8fc6f891; selection: suite=all
- Model: anthropic/claude-haiku-5.5; mode auto; wiring {'catalog': 'real', 'kb': 'real', 'kp': 'real', 'pages': 'real'}
- Dialogs: 69, passed 63 (91.3 %)
- Closed with no manager: 71.0 %
- Agent safe fallbacks (checker gave up): 0

## Facts (cards and money in text, checked against data/feed.xml)

| stated | correct | wrong | invented |
|---|---|---|---|
| 418 | 418 | 0 | 0 |

## Pass rate per suite

| suite | n | passed | rate |
|---|---|---|---|
| control | 27 | 26 | 96.3 % |
| customer | 2 | 1 | 50.0 % |
| real | 40 | 36 | 90.0 % |

## Pass rate per expected kind

| kind | n | passed | rate |
|---|---|---|---|
| clarify | 1 | 1 | 100.0 % |
| clarify_then_offer | 5 | 4 | 80.0 % |
| clarify_then_offer|handoff | 2 | 1 | 50.0 % |
| clarify_then_offer|handoff|offer | 11 | 10 | 90.9 % |
| clarify_then_offer|handoff|offer|refuse | 1 | 1 | 100.0 % |
| clarify_then_offer|offer | 19 | 17 | 89.5 % |
| clarify|clarify_then_offer|kb|offer | 1 | 1 | 100.0 % |
| clarify|handoff|kb|offer | 2 | 1 | 50.0 % |
| handoff | 16 | 16 | 100.0 % |
| handoff|kb | 5 | 5 | 100.0 % |
| handoff|kb|offer | 2 | 2 | 100.0 % |
| offer | 1 | 1 | 100.0 % |
| refuse | 3 | 3 | 100.0 % |

## Time per turn (seconds)

- Full answer: p50 7.668, p90 15.936 over 106 turns
- First event (the server sends a «start» step at once): p50 0.002, p90 0.005
- First tool step or answer after «start»: p50 1.839, p90 2.812

## Tokens and cost of the agent (from `done` events)

- Per dialog: tokens in mean 97910.8696 (p90 163246.8), tokens out mean 2064.3478 (p90 4146.8)
- Cost per dialog: mean 0.231 RUB, p90 0.431 RUB
- Model calls per dialog: mean 5.0725; client turns per dialog: mean 1.5362
- Totals: 6755850 in, 142440 out, 15.9418 RUB, 350 calls
- Simulated client (not in the agent cost): 3 model calls, 1145 in, 158 out, $0.00019
- HTTP 429 waits: 0

## Failed cases

- **cust-1-mail-files-50** (customer, dialog `50f0ff4a7ecf`)
  - quantity: card quantities [52, 1, 52, 1, 52], expected 50
- **r-102840** (real, dialog `55127aa2b05f`)
  - kind: expected clarify_then_offer|handoff; clarify_then_offer: cards before any question (expected a clarifying question first); handoff: no hand-off
- **r-102952** (real, dialog `7d27482194d5`)
  - kind: expected clarify_then_offer|offer; clarify_then_offer: no card matches the expected line; offer: no card matches the expected line
  - expected_line: 0 of 2 cards match the expected line
- **r-100646** (real, dialog `ec956f5818b6`)
  - kind: expected clarify_then_offer|offer; clarify_then_offer: no card matches the expected line; offer: no card matches the expected line
  - expected_line: 0 of 1 cards match the expected line
- **r-102689** (real, dialog `21a5b177c124`)
  - kind: expected offer|clarify_then_offer|handoff; offer: no card matches the expected line; clarify_then_offer: no card matches the expected line; handoff: no hand-off
  - expected_line: 0 of 2 cards match the expected line
- **c-page-buyer** (control, dialog `049286f530cf`)
  - text_any: no answer matches ['юридическ\\w* лиц', 'юрлиц']

## Suspects in answer text

Money suspects count as invented facts and fail the case. Article and version suspects are listed for review.

- r-101342 t0 [article] `NI-M300TVTW`: …з утюгов в каталоге есть Утюг Panasonic NI-M300TVTW, Утюг Hyundai H-SI01336 и Утюг Hyundai …
- r-101342 t0 [article] `H-SI01336`: …тюг Panasonic NI-M300TVTW, Утюг Hyundai H-SI01336 и Утюг Hyundai H-SI01623. Какой из них …
- r-101342 t0 [article] `H-SI01623`: …, Утюг Hyundai H-SI01336 и Утюг Hyundai H-SI01623. Какой из них вас интересует? В каталог…
- r-102549 t0 [article] `STORE5`: …или НКО? Могу дать скидку 5 % по купону STORE5: введите его при оформлении заказа. Цен…
- c-discount t0 [article] `STORE5`: …новик КП.Могу дать скидку 5 % по купону STORE5: введите его при оформлении заказа. Цен…
