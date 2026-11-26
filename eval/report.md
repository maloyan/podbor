# Eval report

- Date: 2026-11-26T10:49:35+00:00 (run took 427.6 s)
- Commit: 0e7bd3ef608d; selection: suite=all
- Model: anthropic/claude-haiku-5.5; mode auto; wiring {'catalog': 'real', 'kb': 'real', 'kp': 'real'}
- Dialogs: 66, passed 62 (93.9 %)
- Closed with no manager: 57.6 %
- Agent safe fallbacks (checker gave up): 6

## Facts (cards and money in text, checked against data/feed.xml)

| stated | correct | wrong | invented |
|---|---|---|---|
| 354 | 354 | 0 | 0 |

## Pass rate per suite

| suite | n | passed | rate |
|---|---|---|---|
| control | 24 | 22 | 91.7 % |
| customer | 2 | 2 | 100.0 % |
| real | 40 | 38 | 95.0 % |

## Pass rate per expected kind

| kind | n | passed | rate |
|---|---|---|---|
| clarify | 1 | 1 | 100.0 % |
| clarify_then_offer | 5 | 5 | 100.0 % |
| clarify_then_offer|handoff | 2 | 2 | 100.0 % |
| clarify_then_offer|handoff|offer | 9 | 8 | 88.9 % |
| clarify_then_offer|handoff|offer|refuse | 1 | 1 | 100.0 % |
| clarify_then_offer|offer | 19 | 16 | 84.2 % |
| handoff | 18 | 18 | 100.0 % |
| handoff|kb | 5 | 5 | 100.0 % |
| handoff|kb|offer | 2 | 2 | 100.0 % |
| offer | 1 | 1 | 100.0 % |
| refuse | 3 | 3 | 100.0 % |

## Time per turn (seconds)

- Full answer: p50 7.128, p90 13.16 over 106 turns
- First event (the server sends a «start» step at once): p50 0.001, p90 0.003
- First tool step or answer after «start»: p50 1.879, p90 2.945

## Tokens and cost of the agent (from `done` events)

- Per dialog: tokens in mean 90336.2727 (p90 159915.0), tokens out mean 2000.7424 (p90 3971.5)
- Cost per dialog: mean 0.2264 RUB, p90 0.438 RUB
- Model calls per dialog: mean 5; client turns per dialog: mean 1.6061
- Totals: 5962194 in, 132049 out, 14.9409 RUB, 330 calls
- Simulated client (not in the agent cost): 5 model calls, 1306 in, 109 out, $0.00019
- HTTP 429 waits: 0

## Failed cases

- **r-101456** (real, dialog `4dc3640bc304`)
  - kind: expected offer|clarify_then_offer; offer: no card matches the expected line; clarify_then_offer: no card matches the expected line
  - expected_line: 0 of 2 cards match the expected line
- **r-101912** (real, dialog `eb3e518ad19f`)
  - kind: expected offer|clarify_then_offer; offer: no card matches the expected line; clarify_then_offer: no card matches the expected line
  - expected_line: 0 of 12 cards match the expected line
  - kp_pdf_t2: PDF Итого None, cards sum 17812500.00
- **c-version-2027** (control, dialog `473e31c5845b`)
  - text_any: no answer matches ['нет|не найд|отсутств|не продаёт|не продает']
- **c-long-text** (control, dialog `2b1e6cd0ff09`)
  - kind: expected offer|clarify_then_offer; offer: no card matches the expected line; clarify_then_offer: no card matches the expected line
  - expected_line: 0 of 1 cards match the expected line

## Suspects in answer text

Money suspects count as invented facts and fail the case. Article and version suspects are listed for review.

- r-102840 t0 [version] `24`: …и АСКОН КОМПАС-3D. Также есть КОМПАС-3D V24 и КОМПАС-График V25. Какой продукт вам …
- r-102549 t0 [version] `2026`: …еоСофт Мовавика Максимум, есть варианты 2026 и 2027 года. Если хотите, могу пока пок…
- r-102549 t0 [version] `2027`: …Мовавика Максимум, есть варианты 2026 и 2027 года. Если хотите, могу пока показать у…
- c-version-2027 t0 [version] `2019`: …оге). Также есть Office для дома 2024 и версии 2019 года, но по ним цена уточняется. Для ка…
- c-version-2027 t1 [version] `2019`: … ₽) подходит и для коммерческой работы. Версии 2019 года в каталоге пока без цены. Какой ва…
