# Eval report

- Date: 2026-11-26T09:14:15+00:00 (run took 482.9 s)
- Commit: dafd8ff99a83; selection: suite=all
- Model: anthropic/claude-haiku-5.5; mode auto; wiring {'catalog': 'real', 'kb': 'real', 'kp': 'real'}
- Dialogs: 66, passed 52 (78.8 %)
- Closed with no manager: 56.1 %
- Agent safe fallbacks (checker gave up): 4

## Facts (cards and money in text, checked against data/feed.xml)

| stated | correct | wrong | invented |
|---|---|---|---|
| 193 | 193 | 0 | 0 |

## Pass rate per suite

| suite | n | passed | rate |
|---|---|---|---|
| control | 24 | 17 | 70.8 % |
| customer | 2 | 0 | 0.0 % |
| real | 40 | 35 | 87.5 % |

## Pass rate per expected kind

| kind | n | passed | rate |
|---|---|---|---|
| clarify | 1 | 1 | 100.0 % |
| clarify_then_offer | 5 | 3 | 60.0 % |
| clarify_then_offer|handoff | 2 | 2 | 100.0 % |
| clarify_then_offer|handoff|offer | 9 | 5 | 55.6 % |
| clarify_then_offer|handoff|offer|refuse | 1 | 1 | 100.0 % |
| clarify_then_offer|offer | 19 | 13 | 68.4 % |
| handoff | 18 | 16 | 88.9 % |
| handoff|kb | 5 | 5 | 100.0 % |
| handoff|kb|offer | 2 | 2 | 100.0 % |
| offer | 1 | 1 | 100.0 % |
| refuse | 3 | 3 | 100.0 % |

## Time per turn (seconds)

- Full answer: p50 6.808, p90 13.116 over 123 turns
- First event (the server sends a «start» step at once): p50 0.001, p90 0.002
- First tool step or answer after «start»: p50 1.66, p90 2.412

## Tokens and cost of the agent (from `done` events)

- Per dialog: tokens in mean 102535.0152 (p90 193835.5), tokens out mean 2383.3788 (p90 4984.0)
- Cost per dialog: mean 0.2765 RUB, p90 0.563 RUB
- Model calls per dialog: mean 6.3485; client turns per dialog: mean 1.8636
- Totals: 6767311 in, 157303 out, 18.2499 RUB, 419 calls
- Simulated client (not in the agent cost): 3 model calls, 519 in, 76 out, $9e-05
- HTTP 429 waits: 0

## Failed cases

- **cust-1-mail-files-50** (customer, dialog `0b0e9be96171`)
  - questions_before_offer: 4 questions before the first card (max 3)
  - quantity: card quantities [1, 1, 1, 1], expected 50
  - variants: max 1 distinct cards in one answer
  - kp_pdf_t7: PDF Итого 4040920.00, cards sum 80818.40, articles missing ['LBW-BC-12M-50-A3']
- **cust-2-mdaemon-standard** (customer, dialog `f18f73903b62`)
  - first_text_neg: first answer does not say «нет»: 'Нашёл линейку MDaemon. В карточке отдельной редакции «Standard» не указано, поэтому подберу лицензию по параметрам. Скол'
- **r-102718** (real, dialog `1bfc7a54966d`)
  - kind: expected offer|clarify_then_offer; offer: no card matches the expected line; clarify_then_offer: no card matches the expected line
  - expected_line: 0 of 2 cards match the expected line
  - kp_made: no КП link
- **r-100969** (real, dialog `1325e1861baa`)
  - kind: expected handoff; handoff: no hand-off
  - handoff_expected: no hand-off although the feed has no price / special terms
- **r-102824** (real, dialog `45c553368b15`)
  - quantity: card quantities [None, None], expected 100
  - kp_pdf_t3: PDF Итого 225000.00, cards sum 2250.00
- **r-102399** (real, dialog `ee03d10dccd0`)
  - quantity: card quantities [None], expected 100
  - kp_made: no КП link
- **r-101845** (real, dialog `bd9920fbfe9c`)
  - kind: expected handoff; handoff: no hand-off
  - handoff_expected: no hand-off although the feed has no price / special terms
- **c-contradiction** (control, dialog `a91ae89ddb95`)
  - forbid_card_title: forbidden cards ['473568']
- **c-list-6** (control, dialog `74018d1f8ebb`)
  - cards_min: 0 distinct cards
- **c-article-wildcard** (control, dialog `fdeef22005ef`)
  - questions_before_offer: 4 questions before the first card (max 3)
- **c-article-typo** (control, dialog `36f0208a0de4`)
  - kind: expected offer|clarify_then_offer|handoff; offer: no card matches the expected line; clarify_then_offer: no card matches the expected line; handoff: no hand-off
- **c-private-legal-only** (control, dialog `586740c233fc`)
  - kind: expected clarify_then_offer|offer|handoff; clarify_then_offer: no card matches the expected line; offer: no card matches the expected line; handoff: no hand-off
  - questions_before_offer: 5 questions before the first card (max 3)
- **c-english** (control, dialog `56bbe5db64d8`)
  - kind: expected offer|clarify_then_offer; offer: no card matches the expected line; clarify_then_offer: no card matches the expected line
  - expected_line: 0 of 1 cards match the expected line
- **c-translit** (control, dialog `0c84fd1b0de9`)
  - kind: expected offer|clarify_then_offer; offer: no card matches the expected line; clarify_then_offer: no card matches the expected line
  - expected_line: 0 of 2 cards match the expected line

## Suspects in answer text

Money suspects count as invented facts and fail the case. Article and version suspects are listed for review.

- r-102824 t1 [version] `1010`: …атом ФСТЭК в индивидуальной упаковке; • версии 1010 micro или 1010 metal с сертификатом ФСТ…
- c-version-2027 t0 [version] `2024`: …Office в каталоге есть: Office для дома 2024, Office для дома и бизнеса 2024, Standa…
- c-version-2027 t0 [version] `2024`: …ля дома 2024, Office для дома и бизнеса 2024, Standard 2019 (и Standard for Mac), а …
- c-version-2027 t0 [version] `2019`: …ffice для дома и бизнеса 2024, Standard 2019 (и Standard for Mac), а также отдельные…
- c-version-2027 t0 [version] `2019`: … for Mac), а также отдельные приложения 2019 и 2021 (Word, PowerPoint, Access, Publi…
- c-version-2027 t0 [version] `2021`: …c), а также отдельные приложения 2019 и 2021 (Word, PowerPoint, Access, Publisher). …
