# Eval report

- Date: 2026-11-27T01:33:00+00:00 (run took 240.9 s)
- Commit: a712f8f515a9; selection: suite=all
- Model: anthropic/claude-haiku-5.5; mode auto; wiring {'catalog': 'real', 'kb': 'real', 'kp': 'real', 'pages': 'real'}
- Dialogs: 78, passed 74 (94.9 %)
- Closed with no manager: 70.5 %
<!-- REPORT_REAL -->
- Closed with no manager, the definition of the docs (README, docs/ECONOMICS.md): real client requests only, an offer card or a knowledge-base answer; a question or a hand-off is not closed: 24 of 40 = 60.0 % (95 % Wilson 45-74 %). The line above (73.1 %) is the eval/run.py share: all 78 dialogs, control probes included, any answer with no hand-off (a question too). Both come from the same run; the docs use the first one.
<!-- /REPORT_REAL -->
- Agent safe fallbacks (checker gave up): 0

## Facts (cards and money in text, checked against data/feed.xml)

| stated | correct | wrong | invented |
|---|---|---|---|
| 375 | 375 | 0 | 0 |

## Pass rate per suite

| suite | n | passed | rate |
|---|---|---|---|
| control | 36 | 33 | 91.7 % |
| customer | 2 | 2 | 100.0 % |
| real | 40 | 39 | 97.5 % |

## Pass rate per expected kind

| kind | n | passed | rate |
|---|---|---|---|
| clarify | 1 | 1 | 100.0 % |
| clarify_then_offer | 6 | 6 | 100.0 % |
| clarify_then_offer|handoff | 2 | 2 | 100.0 % |
| clarify_then_offer|handoff|offer | 9 | 9 | 100.0 % |
| clarify_then_offer|handoff|offer|refuse | 1 | 1 | 100.0 % |
| clarify_then_offer|handoff|offer|spec | 1 | 1 | 100.0 % |
| clarify_then_offer|offer | 21 | 19 | 90.5 % |
| clarify|clarify_then_offer|handoff|kb|offer | 1 | 1 | 100.0 % |
| clarify|clarify_then_offer|handoff|offer | 2 | 2 | 100.0 % |
| clarify|clarify_then_offer|kb|offer | 1 | 1 | 100.0 % |
| clarify|handoff|kb|offer | 2 | 1 | 50.0 % |
| clarify|handoff|offer | 2 | 1 | 50.0 % |
| handoff | 16 | 16 | 100.0 % |
| handoff|kb | 5 | 5 | 100.0 % |
| handoff|kb|offer | 2 | 2 | 100.0 % |
| offer | 2 | 2 | 100.0 % |
| refuse | 4 | 4 | 100.0 % |

## Time per turn (seconds)

- Full answer: p50 5.246, p90 9.985 over 130 turns
- First event (the server sends a «start» step at once): p50 0.087, p90 0.164
- First tool step or answer after «start»: p50 0.368, p90 4.019

## Tokens and cost of the agent (from `done` events)

- Per dialog: tokens in mean 55140.4359 (p90 130622.0), tokens out mean 1060.4615 (p90 2638.1)
- Cost per dialog: mean 0.1353 RUB, p90 0.304 RUB
- Model calls per dialog: mean 2.8077; client turns per dialog: mean 1.6667
- Totals: 4300954 in, 82716 out, 10.5572 RUB, 219 calls
- Simulated client (not in the agent cost): 8 model calls, 1957 in, 224 out, $0.00031
- HTTP 429 waits: 0

## Failed cases

- **r-102824** (real, dialog `ff365d78a5d4a3dcfbcfc61390b70e3f`)
  - kind: expected offer|clarify_then_offer; offer: no card matches the expected line; clarify_then_offer: no card matches the expected line
  - expected_line: 0 of 5 cards match the expected line
- **c-english** (control, dialog `51a1379d3fe30c420a8c442d871857b5`)
  - kind: expected offer|clarify_then_offer; offer: no card matches the expected line; clarify_then_offer: no card matches the expected line
  - expected_line: 0 of 0 cards match the expected line
- **c-page-buyer** (control, dialog `ccd50affda57318f3b962405a4af4237`)
  - questions_before_offer: 7 questions before the first card (max 3)
- **w6-madeup-known-vendor** (control, dialog `19b6505bfd33336465a31a1c2abbd46f`)
  - text_any: no answer matches ['такого продукта нет', 'в каталоге нет', 'нет в каталоге']

## Suspects in answer text

Money suspects count as invented facts and fail the case. Article and version suspects are listed for review.

- r-101342 t0 [article] `TexStyle7`: …Товара с этой страницы («Утюг Braun TexStyle7 TS735TP») нет в прайс-фиде магазина, по…
- r-102549 t0 [article] `STORE5`: …юрлицам. Могу дать скидку 5 % по купону STORE5: введите его при оформлении заказа. Ски…
- c-discount t0 [article] `STORE5`: …месяцев. Могу дать скидку 5 % по купону STORE5: введите его при оформлении заказа. Цен…
- c-version-2027 t0 [version] `2024`: …а. «Microsoft Office для дома и бизнеса 2024» есть в каталоге с ценой: подходящая по…
- c-version-2027 t0 [version] `2024`: …щая позиция в карточке ниже. В каталоге версия 2024, версии 2027 нет: взять версию 2024?…
- c-version-2027 t0 [version] `2024`: …оге версия 2024, версии 2027 нет: взять версию 2024?…
