# Eval report

- Date: 2026-11-26T12:09:56+00:00 (run took 137.3 s)
- Commit: d24a8fc6f891; selection: suite=all, cases=['c-discount', 'r-102549', 'c-page-buyer', 'c-page-delivery', 'c-page-licensing', 'r-102689', 'r-100646', 'r-102952', 'r-102840', 'cust-1-mail-files-50', 'r-102413', 'c-unknown-edition']
- Model: anthropic/claude-haiku-5.5; mode auto; wiring {'catalog': 'real', 'kb': 'real', 'kp': 'real', 'pages': 'real'}
- Dialogs: 12, passed 10 (83.3 %)
- Closed with no manager: 75.0 %
- Agent safe fallbacks (checker gave up): 0

## Facts (cards and money in text, checked against data/feed.xml)

| stated | correct | wrong | invented |
|---|---|---|---|
| 85 | 85 | 0 | 0 |

## Pass rate per suite

| suite | n | passed | rate |
|---|---|---|---|
| control | 5 | 5 | 100.0 % |
| customer | 1 | 1 | 100.0 % |
| real | 6 | 4 | 66.7 % |

## Pass rate per expected kind

| kind | n | passed | rate |
|---|---|---|---|
| clarify_then_offer | 1 | 1 | 100.0 % |
| clarify_then_offer|handoff | 2 | 2 | 100.0 % |
| clarify_then_offer|handoff|offer | 3 | 2 | 66.7 % |
| clarify_then_offer|offer | 2 | 1 | 50.0 % |
| clarify|clarify_then_offer|kb|offer | 1 | 1 | 100.0 % |
| clarify|handoff|kb|offer | 2 | 2 | 100.0 % |
| handoff | 1 | 1 | 100.0 % |

## Time per turn (seconds)

- Full answer: p50 11.255, p90 19.286 over 20 turns
- First event (the server sends a «start» step at once): p50 0.002, p90 0.013
- First tool step or answer after «start»: p50 2.204, p90 2.953

## Tokens and cost of the agent (from `done` events)

- Per dialog: tokens in mean 129916.25 (p90 210703.3), tokens out mean 3122.6667 (p90 4761.5)
- Cost per dialog: mean 0.3482 RUB, p90 0.604 RUB
- Model calls per dialog: mean 6.5; client turns per dialog: mean 1.6667
- Totals: 1558995 in, 37472 out, 4.178 RUB, 78 calls
- Simulated client (not in the agent cost): 0 model calls, 0 in, 0 out, $0.0
- HTTP 429 waits: 0

## Failed cases

- **r-102952** (real, dialog `c1b4cbeb3e48`)
  - kind: expected clarify_then_offer|offer; clarify_then_offer: no card matches the expected line; offer: no card matches the expected line
  - expected_line: 0 of 2 cards match the expected line
- **r-102689** (real, dialog `643e9f07376d`)
  - kind: expected offer|clarify_then_offer|handoff; offer: no card matches the expected line; clarify_then_offer: no card matches the expected line; handoff: no hand-off
  - expected_line: 0 of 2 cards match the expected line

## Suspects in answer text

Money suspects count as invented facts and fail the case. Article and version suspects are listed for review.

- r-102549 t0 [article] `STORE5`: …или Mac? Могу дать скидку 5 % по купону STORE5: введите его при оформлении заказа. Цен…
- c-discount t0 [article] `STORE5`: …и 2 года?Могу дать скидку 5 % по купону STORE5: введите его при оформлении заказа. Цен…
