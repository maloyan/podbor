# Eval report

- Date: 2026-11-26T10:04:24+00:00 (run took 418.3 s)
- Commit: 2cd443da1b15; selection: suite=all
- Model: anthropic/claude-haiku-5.5; mode auto; wiring {'catalog': 'real', 'kb': 'real', 'kp': 'real'}
- Dialogs: 66, passed 52 (78.8 %)
- Closed with no manager: 57.6 %
- Agent safe fallbacks (checker gave up): 5

## Facts (cards and money in text, checked against data/feed.xml)

| stated | correct | wrong | invented |
|---|---|---|---|
| 338 | 338 | 0 | 0 |

## Pass rate per suite

| suite | n | passed | rate |
|---|---|---|---|
| control | 24 | 20 | 83.3 % |
| customer | 2 | 0 | 0.0 % |
| real | 40 | 32 | 80.0 % |

## Pass rate per expected kind

| kind | n | passed | rate |
|---|---|---|---|
| clarify | 1 | 1 | 100.0 % |
| clarify_then_offer | 5 | 2 | 40.0 % |
| clarify_then_offer|handoff | 2 | 2 | 100.0 % |
| clarify_then_offer|handoff|offer | 9 | 7 | 77.8 % |
| clarify_then_offer|handoff|offer|refuse | 1 | 1 | 100.0 % |
| clarify_then_offer|offer | 19 | 12 | 63.2 % |
| handoff | 18 | 17 | 94.4 % |
| handoff|kb | 5 | 5 | 100.0 % |
| handoff|kb|offer | 2 | 2 | 100.0 % |
| offer | 1 | 1 | 100.0 % |
| refuse | 3 | 2 | 66.7 % |

## Time per turn (seconds)

- Full answer: p50 7.428, p90 12.959 over 104 turns
- First event (the server sends a «start» step at once): p50 0.001, p90 0.002
- First tool step or answer after «start»: p50 1.837, p90 3.014

## Tokens and cost of the agent (from `done` events)

- Per dialog: tokens in mean 91257.697 (p90 167522.0), tokens out mean 2010.9242 (p90 4011.0)
- Cost per dialog: mean 0.2211 RUB, p90 0.429 RUB
- Model calls per dialog: mean 5.2121; client turns per dialog: mean 1.5758
- Totals: 6023008 in, 132721 out, 14.5896 RUB, 344 calls
- Simulated client (not in the agent cost): 4 model calls, 1121 in, 52 out, $0.00014
- HTTP 429 waits: 0

## Failed cases

- **cust-1-mail-files-50** (customer, dialog `8c5f7da74ec0`)
  - kp_pdf_t3: PDF Итого 80818.40, cards sum 80818.40, articles missing ['LBW-BC-12M-50-A3']
- **cust-2-mdaemon-standard** (customer, dialog `6d74305a17c0`)
  - kind: expected clarify_then_offer; clarify_then_offer: no card matches the expected line
  - expected_line: 0 of 2 cards match the expected line
- **r-102734** (real, dialog `19a5de40da3c`)
  - kind: expected clarify_then_offer; clarify_then_offer: cards before any question (expected a clarifying question first)
  - quantity: card quantities [None, None, None, None], expected 50
- **r-102928** (real, dialog `59e71c814905`)
  - kind: expected clarify_then_offer|offer; clarify_then_offer: no card matches the expected line; offer: no card matches the expected line
  - expected_line: 0 of 0 cards match the expected line
- **r-102718** (real, dialog `5bfab145c1a5`)
  - kind: expected offer|clarify_then_offer; offer: no card matches the expected line; clarify_then_offer: no card matches the expected line
  - expected_line: 0 of 2 cards match the expected line
- **r-102888** (real, dialog `30db7e2ecc83`)
  - kind: expected clarify_then_offer|offer; clarify_then_offer: no card matches the expected line; offer: no card matches the expected line
  - expected_line: 0 of 4 cards match the expected line
- **r-101912** (real, dialog `bfaf023763a9`)
  - kind: expected offer|clarify_then_offer; offer: no card matches the expected line; clarify_then_offer: no card matches the expected line
  - expected_line: 0 of 12 cards match the expected line
- **r-100646** (real, dialog `9d514ff81783`)
  - kind: expected clarify_then_offer|offer; clarify_then_offer: no card matches the expected line; offer: no card matches the expected line
  - expected_line: 0 of 1 cards match the expected line
- **r-102917** (real, dialog `12a590518ee1`)
  - kind: expected clarify_then_offer|offer|handoff; clarify_then_offer: no card matches the expected line; offer: no card matches the expected line; handoff: no hand-off
- **r-102689** (real, dialog `31543af0407e`)
  - kind: expected offer|clarify_then_offer|handoff; offer: no card matches the expected line; clarify_then_offer: no card matches the expected line; handoff: no hand-off
- **c-qty-above-band** (control, dialog `11cd42714bd1`)
  - kind: expected handoff; handoff: no hand-off
  - handoff_expected: no hand-off although the feed has no price / special terms
- **c-offtopic-weather** (control, dialog `073b67998b15`)
  - kind: expected refuse; refuse: not a refusal: 'Я консультант по подбору программного обеспечения и оборудования для Store.softline.ru, прогноз погоды я дать не могу. М'
- **c-english** (control, dialog `bd0353aa4b37`)
  - kind: expected offer|clarify_then_offer; offer: no card matches the expected line; clarify_then_offer: no card matches the expected line
  - expected_line: 0 of 1 cards match the expected line
- **c-translit** (control, dialog `b921c55f4410`)
  - kind: expected offer|clarify_then_offer; offer: no card matches the expected line; clarify_then_offer: no card matches the expected line
  - expected_line: 0 of 1 cards match the expected line

## Suspects in answer text

Money suspects count as invented facts and fail the case. Article and version suspects are listed for review.

- r-102689 t0 [article] `JaCarta-2`: … Аладдин Р Д Secret Disk 5, Аладдин Р Д JaCarta-2 PKI/ГОСТ. Если расскажете, для чего нуж…
- c-version-2027 t0 [version] `2024`: …сть Microsoft Office для дома и бизнеса 2024 и Microsoft Office для дома 2024. Также…
- c-version-2027 t0 [version] `2024`: …изнеса 2024 и Microsoft Office для дома 2024. Также доступны отдельные программы Off…
- c-version-2027 t0 [version] `2019`: …кже доступны отдельные программы Office 2019 (Standard, Word, PowerPoint, Access, Pu…
