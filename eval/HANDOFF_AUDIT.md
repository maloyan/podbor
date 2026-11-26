# Hand-off audit of the first-turn pass (wave 3 run, 2026-11-26)

Source: `eval/runs/first_turn_w3.jsonl` (40 real requests, spread over all chat files, model claude-haiku-5.5).
25 of 40 first answers were a hand-off (62.5 %). Each one is classed by the shop owner's rules of the kick-off.
No client text is in this file; the request texts stay in `data/chats/` and `eval/runs/` (gitignored).

Classes:
- (j) justified by the owner's rules: no price, not in the catalog, tender, a discount above 5 %, extra documents,
  or a legal-only position for a private person (the shop cannot serve it now);
- (k) the knowledge base or its pages could answer;
- (q) one clarifying question was the right move;
- (c) a priced card existed and should have been shown;
- (o) other.

| Record | Class | Cause (one line) |
|---|---|---|
| 103038 | o | Follow-up on an earlier price request; the agent cannot see it. A person is right; the two card hints were wrong. |
| 102883 | j | The only priced offer is for home use; no offer for a company in the catalog. |
| 102697 | q | Checker gave up on an invented name (safe fallback). Right: KSC comes with the business licences, ask the node count. |
| 102582 | k | The invoice entry answered, but a weaker entry with `handoff: true` in the hits made the agent hand over. |
| 102635 | j | Budget organisation (public procurement) and the page product is not in the feed. |
| 102427 | j | The asked edition is not in the catalog (only the Starter line). |
| 102530 | j | All editions of the line have no price. |
| 102364 | j | Private person; the matching offers are for legal entities only. |
| 102162 | k | Buying from abroad has a KB entry (`foreign_buyer`); a visit to an office is a side question. |
| 101994 | k | Subscription renewal is on the cabinet pages (`docs-subscriptions-prolongation`); the agent read «KB miss» as a hand-off. |
| 102087 | j | Private person; the page offer is for legal entities only. |
| 101733 | j | Product not in the catalog. |
| 101695 | j | Product not in the feed (the site page exists). |
| 101608 | k | «Is the price with VAT?»: the `price_vat` entry answers it; the agent handed over because of the entry flag. |
| 101570 | j | Product not in the catalog. |
| 101514 | j | Product not in the catalog. |
| 101414 | j | All offers of the line have no price. |
| 101355 | j | Private person; no home licence of the product in the catalog. |
| 101299 | q | Checker rejected the client's own product name twice (safe fallback). Right: the line exists, ask which plan. |
| 101183 | j | No priced offer for the asked term. |
| 101238 | j | Follow-up on a quote plus a request for a contract (documents). |
| 101033 | j | Product not in the feed. |
| 100859 | k | «When and where to install» after a purchase: the delivery entry and the fulfilment page answer it. |
| 100972 | c | The server licence card was priced and found; the agent handed over a compatibility detail instead of showing it. |
| 100778 | j | Russian OS for a home PC: the catalog offers are for organisations only. |

## Counts

| Class | n | share of hand-offs |
|---|---|---|
| j | 16 | 64 % |
| k | 5 | 20 % |
| q | 2 | 8 % |
| c | 1 | 4 % |
| o | 1 | 4 % |

## Causes of k, q, c and the fixes (wave 4)

1. `kb_search` said «нужен менеджер» when ANY hit had `handoff: true` (102582, 101608). Now only the best hit decides,
   and its hint names the owner's hand-off list.
2. `kb_search` with no hit said «передай менеджеру» (100859, 101994, 102162, 100972). Now it says: answer honestly,
   ask one question if useful, set `confidence=low`; the server offers the operator with a button. The `handoff`
   tool refuses a reason that only says «нет в базе знаний».
3. The prompt listed «вопроса нет в базе знаний» as a hand-off reason. Rule 5 now holds the owner's list only.
4. A checker failure on unknown names ended in the safe hand-off (102697, 101299). Now the server deletes the
   sentences with those names and keeps the rest when a real answer or question stays (confidence low).
5. A priced exact pick with no card in the answer (100972): the server shows the card (the card holds the buy link).
6. The knowledge base gained 7 entries and a fallback over the 23 help pages (95 chunks), so post-purchase questions
   find an answer with the page as the source.

Every hand-off now carries a reason code (`no_price`, `not_in_catalog`, `special_terms`, `tender`, `documents`,
`client_request`, `low_confidence`, `checker_fallback`), stored in `dialogs.handoff_code` and counted in
`GET /api/manager/stats` → `handoff_codes`.

## After the fixes (wave 4 run, same 40 records, before the catalog re-ingest)

| | wave 3 | wave 4 |
|---|---|---|
| hand-off | 25 (62.5 %) | 15 (37.5 %) |
| offer | 10 (25.0 %) | 15 (37.5 %) |
| knowledge base answer | 1 (2.5 %) | 5 (12.5 %) |
| question | 4 (10.0 %) | 5 (12.5 %) |
| closed with no manager after turn 1 | 37.5 % | 62.5 % |
| card facts correct | 122 of 122 | 143 of 143 |

Hand-off codes of the 15: not_in_catalog 6, low_confidence 3, client_request 2, no_price 1, documents 1,
special_terms 1, checker_fallback 1 (`var/dialogs_w4.sqlite`). Report: `eval/first_turn.md`.
