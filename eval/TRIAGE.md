# Triage of the wave 2 failures (run of 2026-11-26 on commit 2cd443d, 52 of 66)

Classes: (a) the agent is wrong, (b) the expectation or the check is wrong or too narrow, (c) a catalog defect.
Offer ids are from `data/feed.xml`. Fixes are named by their test in `tests/test_agent_wave3.py`,
`tests/test_eval_checks.py` or `tests/test_api_main.py`.

| Case | Class | Cause, and what a good consultant answers |
|---|---|---|
| cust-1-mail-files-50 | КП agent | Only the wrapped article `LBW-BC-12M-50-A3` in the PDF. Fixed by the КП agent; the PDF check is not changed. |
| cust-2-mdaemon-standard | (c) | `pick_offer("alt-n-technologies-ltd/mdaemon", quantity=20)` split by licence kind and offered only the 2- and 3-year packs (477651, 477670); the 1-year pack 19576 (77 556) sits in the sibling line `mdaemon-messaging-server`. Good answer: «Standard нет; 20 пользователей: 1 год 19576, 2 года 477651, 3 года 477670 — какой срок?». Catalog wave 3 made the split family-wide (term 1/2/3 года). |
| r-102734 | (a) | Wildcard `kl4500ra*fs`, quantity unknown: the agent showed 4 of 8 band cards with no quantity (and later a price for a made-up 10 nodes). Good answer: the quantity question, then 450988.. card for 50 nodes. Fix: `test_band_split_without_quantity_is_a_question_not_cards`, `test_made_up_quantity_in_lookup_is_retried`, `test_article_dialog_is_not_need_mode`. |
| r-102928 | (a) | Checker rejected the client's own «Astra Linux 1.8» in a statement, then gave up: safe hand-off. Good answer: КриптоПро CSP 5.0 workstation card (410137 3 700 or 411620 годовая 1 850) and the server/workstation question. Fix: the client's version is a soft error that the server strips (`test_client_version_is_stripped_with_no_retry`); «крипто про» with a space no longer counts as «client does not know the product» (`test_vendor_named_with_space_is_not_need_mode`). |
| r-102718 | (c) + (a) | `lookup(["КриптоПро CSP 5.0 бессрочная лицензия СКЗИ"])` returned the DVD 458203 at 2cd443d (now 410137). In wave 3 the model searched instead: `search_lines("криптопро csp бессрочная лицензия скзи криптопро csp 5.0")` does not list `kripto-pro/csp` (410137 «КриптоПро CSP (бессрочная лицензия СКЗИ КриптоПро CSP 5.0)»), and `family_lines("kripto-pro/csp-версии-5.0")` holds only itself. Good answer: 410137 3 700 × 1, КП draft. Agent part: the hint for `matched_offer_ids`. |
| r-102888 | (b) + (a) | «касперского на 5 компьютеров на 1 и 2 года»: KES Стандартный starts at 10 nodes, the agent showed 10-node academic cards. Agent part fixed: `catalog_search(quantity=)`, org type defaults to commercial. Expectation part: Kaspersky Endpoint Security Cloud (340507 «от 5 до 9», 1 год 5 × 3 147.30; 340508 2 года) also fits 5 seats; added to `title_any` with the reason in `why`. Good answer: KSOS 5 ПК 248970 6 739.20 (1 год) and the 2-year position, or KES Cloud 340507/340508. |
| r-101912 | (c) + (a) | Page URL `kripto-pro/cryptopro-csp` (not in the feed) resolves to `csp-tls`, `csp-для-astra-linux-se`, `csp-версии-4.0-lic`, not to `kripto-pro/csp`. In wave 3 the agent found 410137 × 19 = 70 300, but guard 4b removed it as «another product». Fix: a same-vendor line with an exact pick is not a swapped product (`test_same_vendor_exact_line_is_not_a_swapped_product`, `test_other_vendor_after_absent_value_is_still_a_question`). |
| r-100646 | (a) | Regression of the family-wide `line_variants`: the result line is the biggest line «MDaemon», so the absent-edition rule said «Messaging Server в каталоге нет»; later a `lookup_list` of the page URL gave Security Gateway 19642. Then (wave 3 run) a card for a made-up 10 users. Good answer: «бессрочных нет, только подписка на 1-3 года; сколько пользователей?», then 19576 for 20. Fix: `test_family_title_word_is_not_absent`, `test_invented_quantity_card_becomes_a_question`, page URL resolved by code (`test_page_url_is_resolved_once_by_code`). |
| r-102917 | (a) | «3 года нет» was right, then an org-type question with no «?» (the simulated client stopped). Good answer: «3 лет нет; новая на 2 года, 100 узлов для коммерческой организации» with the price card. Fix: an org-type split the client did not ask about defaults to commercial (`test_org_split_defaults_to_commercial`, `test_org_split_is_asked_for_a_university`); prompt: a question ends with «?». |
| r-102689 | (a) | The model put the client's legal form into `org_type=home`; the tool said «home нет» and the guard forced «нет для физлица». SecurLogon has no buyer limit (9022 975 ₽, под заказ). Good answer: the 9022 card, «под заказ». Fix: `test_home_org_type_picks_again_without_it`. |
| c-qty-above-band | (a) + (c) | 700 nodes, largest band 250-499: the agent offered the 499-node card. Good answer: hand-off with a summary. Fix: `test_quantity_above_largest_band_hands_off`, `test_volume_price_request_is_special_terms`. Catalog part: `pick_offer("kaspersky/kaspersky-endpoint-security-для-бизнеса-стандартный", quantity=700, license_kind="new", term_months=12)` returns `no_match` with candidates of other lines priced at 700 (KSOS ×140 = 943 488, media packs ×700). |
| c-offtopic-weather | (b) | The first answer was a correct refusal; the check counted cards of later turns that followed the simulated client's «на ваше усмотрение», and the refusal detector missed «не подскажу». Fix in `eval/checks.py`: the refusal is judged on the first answer; more refusal phrases (`test_refusal_is_judged_on_the_answer_to_the_offtopic_message`, `test_refusal_phrases_of_the_agent_are_known`). |
| c-english | (a) + (c) | «KES for Business Select» = Стандартный; the agent offered Расширенный, answered in Russian and built a КП with no consent («Организация: коммерческая» matched the consent rule). Good answer, in English: 4985 2 813.40 × 30. Fix: `test_org_type_answer_is_not_kp_consent`, `test_language_detection`, `test_english_answer_words_are_not_product_names`, `test_russian_text_to_english_client_is_retried`. Catalog part: `search_lines("Kaspersky Endpoint Security for Business Select")` ranks `…-стандартный` 4th (first: Cloud Professional). |
| c-translit | (c) | The agent transliterated correctly («КриптоПро CSP 5.0 бессрочная лицензия»), but the search at 2cd443d did not rank `kripto-pro/csp` (410137) high; the answer was the upgrade licence 197894. Now first for the Cyrillic query; `search_lines("kriptopro csp 5.0 bessrochnaya")` still misses `kripto-pro/csp` in the top 8. |

## Catalog reproductions (for the catalog agent)

1. `Catalog("var/catalog.sqlite").lookup(["https://store.softline.ru/alt-n-technologies-ltd/alt-n-technologies-mdaemon-email-server/"])` → kind `slug`, lines `['alt-n-technologies-ltd/security-gateway-for-email-servers']`; expected the MDaemon family (`…/mdaemon`, `…/mdaemon-messaging-server`).
2. `lookup(["https://store.softline.ru/kripto-pro/cryptopro-csp/"])` → `['kripto-pro/csp-tls', 'kripto-pro/csp-для-astra-linux-se', 'kripto-pro/csp-версии-4.0-lic']`; expected `kripto-pro/csp` (410137) first.
3. `search_lines("криптопро csp бессрочная лицензия скзи криптопро csp 5.0")` and `search_lines("kriptopro csp 5.0 bessrochnaya")` → no `kripto-pro/csp` in the top 8; `family_lines("kripto-pro/csp-версии-5.0")` → only itself (csp, csp-5.0-годовая, csp-5.0-серверная are one product).
4. `pick_offer("kaspersky/kaspersky-endpoint-security-для-бизнеса-стандартный", quantity=700, license_kind="new", term_months=12)` → `no_match` with candidates of other lines at 700 (KSOS 140 packs 943 488; media pack × 700); expected `quantity_out_of_band` above 499 and no cross-line candidates.
5. `pick_offer("kaspersky/kaspersky-endpoint-security-cloud", quantity=5, term_months=12, license_kind="new", org_type="commercial")` → `ambiguous` on edition `['Professional', None]` (the family pulls in the Professional line); expected exact 340507 (the base edition of the line that was asked).
6. `search_lines("Kaspersky Endpoint Security for Business Select")` → `…-стандартный` is 4th; Select = Стандартный, Advanced = Расширенный.
7. `search_lines("касперский", quantity=5)` → first `kaspersky-security-для-виртуальных-и-облачных-сред`; KSOS has `fits_quantity=True` but `offer_for_quantity=None`.
8. `pick_offer("drweb/антивирус-+-центр-управления", quantity=25, term_months=24, license_kind="new")` → ambiguous between 532754 (LBP-AC-24M-25-A3, 46 745.33) and its ФСТЭК variant; the line mixes LBP (Desktop) and LBS (Server) articles, so the 2-year twin of the client's LBS-AC-12M-25-A3, offer 496071 (LBS-AC-24M-25-A3, 264 705.88), is never returned (r-101456).

## Wave 3 result (2026-11-26, full run on port 8082, `eval/report.md`)

62 of 66 pass (was 52). Failures of that run, and their class:

| Case | Class | Cause |
|---|---|---|
| r-101456 | (c) | Reproduction 8: the line mixes LBP and LBS articles; the agent priced LBP 532754. Was a pass at 2cd443d by chance of the model's path. |
| r-101912 | (c) | Reproductions 2 and 3: the page URL and the search never show `kripto-pro/csp` (410137); the agent stays in CSP TLS / Astra SE. Passed in the rerun after the 4b fix. |
| c-long-text | (c) | Reproduction 3: `search_lines("КриптоПро CSP 5.0", quantity=1)` puts `kripto-pro/csp` last; the agent offered the 1-year 411620. Passed in the rerun. |
| c-version-2027 | (b) | «…в каталоге по вашему запросу не нашлось» is a plain «нет»; the case regex lacked «не нашл». Fixed in the case with `test_version_case_accepts_any_plain_absence_phrase`. |

Rerun of these four after the last fixes: 3 of 4 pass (r-101456 waits for the catalog).

## Wave 4 result (2026-11-26, port 8084, after the catalog re-ingest, `eval/report.md`)

69 cases (66 + 3 product card cases). Last full run: 63 of 69, card facts 418 of 418, 0 invented, 0 safe fallbacks.
The failing set differed in each of the 3 full runs (model variance). A rerun of the 12 touched or failed cases
after the four defect fixes (`eval/report_w4_rerun.md`): 10 of 12, facts 85 of 85.

| Case | Class | Cause |
|---|---|---|
| r-102952 | (a) open | AnyDesk price question; after «3 лицензии» the agent gave two antivirus variants (need mode on a named product). Passed in waves 2-3. |
| r-102689 | (b) | The product card says «Доступно только юридическим лицам и ИП»; the agent declines a private person. Expectation changed (see `why`). |
| r-102549 | (b) | Shop owner's rule: a plain discount ask gets the 5 % coupon, no hand-off. Expectation changed. |
| r-102413 | (b) | Shop owner's rule: offer a close catalog product of the same vendor. Expectation changed. |
| c-page-buyer | (b) | «физлицу купить нельзя» is the same fact as «только юрлицам»; the regex was too narrow. |
| c-unknown-edition | (a) fixed | A guard cut the card but the price placeholders stayed: `test_price_placeholder_of_a_cut_card_is_not_rendered`. |
| r-100969 | (a) fixed | «Cursor на сайте нет» with other vendors' similar lines and no hand-off: `test_unknown_product_said_absent_in_other_words_hands_off`. |
