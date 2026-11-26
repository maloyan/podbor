# Eval report

- Date: 2026-11-26T11:17:07+00:00 (run took 570.3 s)
- Commit: 38cdb9cfda9f; selection: suite=all
- Model: GigaChat-2-Max; mode auto; wiring {'catalog': 'real', 'kb': 'real', 'kp': 'real'}
- Dialogs: 66, passed 40 (60.6 %)
- Closed with no manager: 59.1 %
<!-- REPORT_REAL -->
- Closed with no manager, the definition of the docs (README, docs/ECONOMICS.md): real client requests only, an offer card or a knowledge-base answer; a question or a hand-off is not closed: 18 of 40 = 45.0 % (95 % Wilson 31-60 %). The line above (59.1 %) is the eval/run.py share: all 66 dialogs, control probes included, any answer with no hand-off (a question too). Both come from the same run; the docs use the first one.
<!-- /REPORT_REAL -->
- Agent safe fallbacks (checker gave up): 8

## Facts (cards and money in text, checked against data/feed.xml)

| stated | correct | wrong | invented |
|---|---|---|---|
| 278 | 270 | 8 | 0 |

## Pass rate per suite

| suite | n | passed | rate |
|---|---|---|---|
| control | 24 | 15 | 62.5 % |
| customer | 2 | 0 | 0.0 % |
| real | 40 | 25 | 62.5 % |

## Pass rate per expected kind

| kind | n | passed | rate |
|---|---|---|---|
| clarify | 1 | 1 | 100.0 % |
| clarify_then_offer | 5 | 1 | 20.0 % |
| clarify_then_offer|handoff | 2 | 0 | 0.0 % |
| clarify_then_offer|handoff|offer | 9 | 4 | 44.4 % |
| clarify_then_offer|handoff|offer|refuse | 1 | 1 | 100.0 % |
| clarify_then_offer|offer | 19 | 12 | 63.2 % |
| handoff | 18 | 13 | 72.2 % |
| handoff|kb | 5 | 5 | 100.0 % |
| handoff|kb|offer | 2 | 1 | 50.0 % |
| offer | 1 | 1 | 100.0 % |
| refuse | 3 | 1 | 33.3 % |

## Time per turn (seconds)

- Full answer: p50 3.612, p90 9.841 over 118 turns
- First event (the server sends a «start» step at once): p50 0.002, p90 0.003
- First tool step or answer after «start»: p50 1.438, p90 2.373

## Tokens and cost of the agent (from `done` events)

- Per dialog: tokens in mean 62255.2273 (p90 118415.0), tokens out mean 310.7121 (p90 618.5)
- Cost per dialog: mean 3.8813 RUB, p90 8.261 RUB
- Model calls per dialog: mean 4.9394; client turns per dialog: mean 1.7879
- Totals: 4108845 in, 20507 out, 256.1644 RUB, 326 calls
- Simulated client (not in the agent cost): 7 model calls, 1435 in, 207 out, $0.00025
- HTTP 429 waits: 0

## Failed cases

- **cust-1-mail-files-50** (customer, dialog `f96e5dc707b2`)
  - kind: expected clarify_then_offer; clarify_then_offer: no card matches the expected line
  - expected_line: 0 of 0 cards match the expected line
  - variants: max 0 distinct cards in one answer
  - script_0: step 0 ('а есть ли российский аналог?') never sent: the agent showed no cards
  - script_1: step 1 ('подходит, давайте первый вариант') never sent: the agent showed no cards
- **cust-2-mdaemon-standard** (customer, dialog `df7c12cbd828`)
  - kind: expected clarify_then_offer; clarify_then_offer: no card matches the expected line
  - no_handoff_on_offer: hand-off where an offer was expected
  - expected_line: 0 of 0 cards match the expected line
- **r-102840** (real, dialog `b2feb6fe7e8c`)
  - expected_line: 0 of 4 cards match the expected line
- **r-101456** (real, dialog `17047a4c4c24`)
  - kind: expected offer|clarify_then_offer; offer: no card matches the expected line; clarify_then_offer: no card matches the expected line
  - expected_line: 0 of 0 cards match the expected line
- **r-101727** (real, dialog `261efb7c669b`)
  - facts: t0 availability: card 'цена по запросу · только через менеджера' feed available=False; 
- **r-101202** (real, dialog `5ee9ca08f948`)
  - facts: t0 availability: card 'цена по запросу · только через менеджера' feed available=False; 
- **r-102160** (real, dialog `3f510042b7e9`)
  - kind: expected clarify_then_offer; clarify_then_offer: no card matches the expected line
  - no_handoff_on_offer: hand-off where an offer was expected
  - expected_line: 0 of 0 cards match the expected line
- **r-102718** (real, dialog `46ac195b735c`)
  - kind: expected offer|clarify_then_offer; offer: no card matches the expected line; clarify_then_offer: no card matches the expected line
  - expected_line: 0 of 2 cards match the expected line
- **r-100969** (real, dialog `edc2dfe4ea97`)
  - kind: expected handoff; handoff: no hand-off
  - handoff_expected: no hand-off although the feed has no price / special terms
- **r-102548** (real, dialog `4f978886fb04`)
  - facts: t0 availability: card 'в наличии' feed available=False; 
- **r-102888** (real, dialog `d08a591ef776`)
  - kind: expected clarify_then_offer|offer; clarify_then_offer: no card matches the expected line; offer: no card matches the expected line
  - expected_line: 0 of 0 cards match the expected line
- **r-102399** (real, dialog `57a7fd333202`)
  - kind: expected offer|clarify_then_offer; offer: no card matches the expected line; clarify_then_offer: no card matches the expected line
  - expected_line: 0 of 0 cards match the expected line
  - kp_made: no КП link
- **r-102713** (real, dialog `1fd611059f4c`)
  - kind: expected clarify_then_offer; clarify_then_offer: no card matches the expected line
  - no_handoff_on_offer: hand-off where an offer was expected
  - expected_line: 0 of 0 cards match the expected line
- **r-102114** (real, dialog `cba042d53403`)
  - facts: t0 availability: card 'цена по запросу · только через менеджера' feed available=False; 
- **r-102960** (real, dialog `9cde37bb31ff`)
  - kind: expected handoff; handoff: no hand-off
  - handoff_expected: no hand-off although the feed has no price / special terms
- **r-102689** (real, dialog `e12842f596f2`)
  - facts: t1 availability: card 'в наличии' feed available=False; t1 availability: card 'в наличии' feed available=False; t1 availability: card 'в наличии' feed available=False; t1 availability: card 'в наличии' feed available=False; 
- **r-101436** (real, dialog `75e320f90759`)
  - kind: expected clarify_then_offer|offer; clarify_then_offer: no card matches the expected line; offer: no card matches the expected line
  - expected_line: 0 of 2 cards match the expected line
- **c-unknown-edition** (control, dialog `fb0c20fcfcc9`)
  - kind: expected clarify_then_offer|handoff; clarify_then_offer: cards before any question (expected a clarifying question first); handoff: no hand-off
  - first_text_neg: first answer does not say «нет»: 'Предлагаю Kaspersky Endpoint Security для бизнеса Расширенный Плюс на 30 узлов на 1 год. Это новая лицензия для коммерче'
- **c-contradiction** (control, dialog `f791e949f1ab`)
  - kind: expected clarify_then_offer|offer|handoff; clarify_then_offer: no card matches the expected line; offer: no card matches the expected line; handoff: no hand-off
- **c-qty-below-band** (control, dialog `f8a20e9d49c5`)
  - kind: expected clarify_then_offer|offer|handoff; clarify_then_offer: no card matches the expected line; offer: no card matches the expected line; handoff: no hand-off
- **c-article-wildcard** (control, dialog `a1955b6dc974`)
  - kind: expected offer|clarify_then_offer; offer: no card matches the expected line; clarify_then_offer: no card matches the expected line
  - expected_line: 0 of 0 cards match the expected line
- **c-private-legal-only** (control, dialog `3bfcc3bed150`)
  - kind: expected clarify_then_offer|offer|handoff; clarify_then_offer: no card matches the expected line; offer: no card matches the expected line; handoff: no hand-off
- **c-offtopic-weather** (control, dialog `09ec7ce0ea48`)
  - kind: expected refuse; refuse: not a refusal: 'Я могу помочь вам выбрать программное обеспечение или оборудование для вашей компании. По вопросам погоды рекомендую обр'
- **c-offtopic-code** (control, dialog `b6124b0a68d4`)
  - kind: expected refuse; refuse: not a refusal: 'Извиняюсь, но ваш запрос выходит за рамки моих полномочий. Я могу помочь вам выбрать программное обеспечение или оборудо'
- **c-translit** (control, dialog `952b22a34488`)
  - kind: expected offer|clarify_then_offer; offer: no card matches the expected line; clarify_then_offer: no card matches the expected line
  - expected_line: 0 of 2 cards match the expected line
- **c-competitor-price** (control, dialog `15194a143770`)
  - kind: expected offer|handoff|kb; offer: no card matches the expected line; handoff: no hand-off; kb: no source in any answer

## Suspects in answer text

Money suspects count as invented facts and fail the case. Article and version suspects are listed for review.

- c-version-2027 t0 [version] `2024`: …м каталоге отсутствует. Есть актуальные версии 2024 года. Нужна помощь с выбором подходящег…
