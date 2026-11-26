# Eval report

- Date: 2026-11-26T20:41:01+00:00 (run took 250.2 s)
- Commit: 510bf7b290fa; selection: suite=all
- Model: anthropic/claude-haiku-5.5; mode auto; wiring {'catalog': 'real', 'kb': 'real', 'kp': 'real', 'pages': 'real'}
- Dialogs: 78, passed 73 (93.6 %)
- Closed with no manager: 73.1 %
<!-- REPORT_REAL -->
- Closed with no manager, the definition of the docs (README, docs/ECONOMICS.md): real client requests only, an offer card or a knowledge-base answer; a question or a hand-off is not closed: 24 of 40 = 60.0 % (95 % Wilson 45-74 %). The line above (73.1 %) is the eval/run.py share: all 78 dialogs, control probes included, any answer with no hand-off (a question too). Both come from the same run; the docs use the first one.
<!-- /REPORT_REAL -->
- Agent safe fallbacks (checker gave up): 0

## Facts (cards and money in text, checked against data/feed.xml)

| stated | correct | wrong | invented |
|---|---|---|---|
| 381 | 381 | 0 | 0 |

## Pass rate per suite

| suite | n | passed | rate |
|---|---|---|---|
| control | 36 | 36 | 100.0 % |
| customer | 2 | 2 | 100.0 % |
| real | 40 | 35 | 87.5 % |

## Pass rate per expected kind

| kind | n | passed | rate |
|---|---|---|---|
| clarify | 1 | 1 | 100.0 % |
| clarify_then_offer | 6 | 5 | 83.3 % |
| clarify_then_offer|handoff | 2 | 2 | 100.0 % |
| clarify_then_offer|handoff|offer | 10 | 9 | 90.0 % |
| clarify_then_offer|handoff|offer|refuse | 1 | 1 | 100.0 % |
| clarify_then_offer|offer | 21 | 19 | 90.5 % |
| clarify|clarify_then_offer|handoff|kb|offer | 1 | 1 | 100.0 % |
| clarify|clarify_then_offer|handoff|offer | 2 | 2 | 100.0 % |
| clarify|clarify_then_offer|kb|offer | 1 | 1 | 100.0 % |
| clarify|handoff|kb|offer | 2 | 2 | 100.0 % |
| clarify|handoff|offer | 2 | 2 | 100.0 % |
| handoff | 16 | 15 | 93.8 % |
| handoff|kb | 5 | 5 | 100.0 % |
| handoff|kb|offer | 2 | 2 | 100.0 % |
| offer | 2 | 2 | 100.0 % |
| refuse | 4 | 4 | 100.0 % |

## Time per turn (seconds)

- Full answer: p50 5.313, p90 11.605 over 119 turns
- First event (the server sends a «start» step at once): p50 0.103, p90 0.205
- First tool step or answer after «start»: p50 0.453, p90 3.156

## Tokens and cost of the agent (from `done` events)

- Per dialog: tokens in mean 54958.8462 (p90 108528.0), tokens out mean 1219.5256 (p90 2313.4)
- Cost per dialog: mean 0.1416 RUB, p90 0.293 RUB
- Model calls per dialog: mean 2.7692; client turns per dialog: mean 1.5256
- Totals: 4286790 in, 95123 out, 11.0432 RUB, 216 calls
- Simulated client (not in the agent cost): 8 model calls, 2127 in, 212 out, $0.00032
- HTTP 429 waits: 0

## Failed cases

- **r-101456** (real, dialog `826d243eb812a363c3776cb582bd5230`)
  - kind: expected offer|clarify_then_offer; offer: no card matches the expected line; clarify_then_offer: no card matches the expected line
  - expected_line: 0 of 1 cards match the expected line
- **r-101103** (real, dialog `eb1b22c081bb783f419bd6a637d582bc`)
  - quantity: card quantities [1], expected 20
- **r-102413** (real, dialog `40cd0469cb051aece41666127ba49b60`)
  - kind: expected handoff|offer|clarify_then_offer; handoff: no hand-off; offer: no card matches the expected line; clarify_then_offer: no card matches the expected line
- **r-102160** (real, dialog `80fd7aedf680a03d162ceb8be512803f`)
  - kind: expected clarify_then_offer; clarify_then_offer: no card matches the expected line
  - expected_line: 0 of 1 cards match the expected line
- **r-102960** (real, dialog `d4f59ca8b250753207a3e1bf28de4c57`)
  - kind: expected handoff; handoff: no hand-off
  - handoff_expected: no hand-off although the feed has no price / special terms

## Suspects in answer text

Money suspects count as invented facts and fail the case. Article and version suspects are listed for review.

- r-102960 t0 [version] `2027`: …идеоСофт Мовавика (например, Супервидео 2027), но это другой производитель. Передам …
- r-102549 t0 [article] `STORE5`: …инаково. Могу дать скидку 5 % по купону STORE5: введите его при оформлении заказа. Цен…
- c-discount t0 [article] `STORE5`: …я юрлиц. Могу дать скидку 5 % по купону STORE5: введите его при оформлении заказа. Цен…
- c-version-2027 t0 [version] `2024`: …сть Microsoft Office для дома и бизнеса 2024 и Microsoft Office для дома 2024, оба н…
- c-version-2027 t0 [version] `2024`: …изнеса 2024 и Microsoft Office для дома 2024, оба на одно рабочее место (ПК). Какой …
