# SPEC v2: «Подбор», pre-sale selection agent for Store.softline.ru

Task: ИИкузница 2026, «ИИ агент поддержки» (track «Клиентские сценарии»). This file is the contract between the modules. Keep it true when a module changes.

## 1. Scope (from the task card and the customer's slides)
The agent is a chat helper on a shop page. It helps a client choose a product.
1. The client knows the product: check editions and versions against the feed, ask for missing data (users or nodes, term, new or renewal, organisation type), offer the exact position.
2. The client does not know the product: find the requirements (task, size, infrastructure, budget), offer 2 variants with reasons.
3. Answer product questions with a visible source (example: «а есть ли российский аналог?»).
4. Optional: a draft КП by the Softline template after the client agrees, for a check by a manager.
5. When the feed cannot answer (no price, special terms, no match): say it and hand the dialog to a manager with a summary.
Out of scope: phone, mail, invoices, CRM and 1С links, order history, client discounts.
Given limits: no API of the shop, the cabinet, CRM, 1С. Input data = the feed file, public shop pages, the knowledge base links, real client requests.

## 2. Feed facts that the code must respect (measured on the feed of 2026-11-25)
- 136,040 offers. Price > 0 for 55,771 (41 %). `available=true` for 44,601 (all priced). Price 0 means «цена по запросу».
- `vendorCode` (Артикул) is empty for 91,062 offers. КП article = `vendorCode`, else `ID Store <offer id>`.
- 12,044 names are cut and end with a comma. Display name = name without the trailing comma + the key params.
- Params repeat: one offer can hold several `<param name="К-во узлов">` (for example 15, 16, 17, 18, 19). A dict loses them. Store params as lists.
- The band of users or nodes comes from `К-во узлов` (min..max of the list), `К-во пользователей до`, and `sales_notes` («Кол-во от 15 до 19 шт.»). `sales_notes` and «Минимальная покупка: от N до M шт.» in the description give the allowed purchase quantity.
- Price unit (40 shop pages checked, `docs/PRICE_UNIT.md`): the feed price is ALWAYS the price of one cart unit (шт.). A quantity range wider than 1 is a per-seat band (`per_unit`). A pack size N > 1 with quantity fixed at 1 (or open) means one шт. covers N seats (`per_pack`). Open quantity with no pack: `per_unit`, any quantity (Visio «на 1 ПК», hardware).
- «Версия» has a real value in 1.6 % of offers. Edition, licence kind (новая, продление, обновление, Cross-grade / «Перекрестное обновление», техподдержка, академическая) and term are in the name, mostly in the bracket text, and partly in the params `Тип лицензии`, `Срок действия`, `Тип организации`.
- Several offers can have IDENTICAL names and differ only by band and `vendorCode` (Kaspersky Endpoint Security: 391 offers).
- `group_id` is one vendor line inside one category, not a product family. 8,125 hardware offers have no `group_id`.
- Categories: 54 roots, 497 on level 2, 8,760 on level 3. Offers attach to 335 categories. Level-3 names are product names.
- «Номер записи в реестре отечественного ПО» is filled for 0.9 % of offers and is absent for Kaspersky, Dr.Web, МойОфис. It cannot be the only Russian flag.
- `Пользователь` (Юрлицо / Физлицо) is noisy. Use it as a hint, not as a filter.
- Need words («защитить почту») are not in the offer text. The link from a need to products goes through categories.
- «MDaemon Standard» does not exist in the feed: 510 MDaemon offers, 0 with «Standard».

## 3. Layout
```
app/catalog/   ingest.py, names.py, store.py, search.py, variants.py, russian.py, needs.py   (module A)
app/agent/     llm.py, loop.py, tools.py, memory.py, checker.py, prompts.py                   (module B)
app/api/       main.py (FastAPI), sse.py, manager.py                                          (module B)
app/kb/        kb.py + entries.yaml                                                           (module D)
app/kp/        kp.py + fonts/                                                                 (module D)
web/           index.html (demo shop page), widget.js, widget.css, manager.html               (module C)
eval/          cases/*.yaml, run.py, report.md                                                (module E)
tests/         test_<module>_*.py
data/          feed.xml, chats/, kp_template.pdf (not in git), README.md
var/           catalog.sqlite, dialogs.sqlite, kp/*.pdf, logs/ (not in git)
```
Python 3.12, `uv`, FastAPI, SQLite (FTS5), httpx, pydantic v2, reportlab, pytest. No vector database. No web framework on the front end.
Commands (Makefile): `make setup`, `make ingest`, `make test`, `make run`, `make eval`.

## 4. Module A: catalog (pure Python, no model)
`ingest.py`: `python -m app.catalog.ingest data/feed.xml var/catalog.sqlite`. Streams the XML (`iterparse`, constant memory), writes tables, builds indexes, finishes in minutes, prints counts. Idempotent: it writes to a temp file and renames it.
Derived fields per offer: `display_name`, `article`, `price` (Decimal or None), `available`, `band_from`, `band_to`, `qty_min`, `qty_max`, `price_unit` (`per_unit` | `per_pack`), `edition`, `license_kind` (`new` | `renewal` | `upgrade` | `crossgrade` | `support` | `subscription` | `other`), `term_months` (int, 0 = бессрочная, None = unknown), `org_type` (`commercial` | `academic` | `government` | `nonprofit` | `home` | None), `delivery` (`electronic` | `physical`), `product_type` (`software` | `hardware`), `line_id`, `family_id`, `support_level`, `support_months`, `purpose`, `arch`, `buyer` (`legal` | `private` | `any` | None) + `buyer_note`, `russian_url`.
Product line (`line_id`): the unit that a client means by a product name, for example «Kaspersky Endpoint Security для бизнеса Стандартный», «MDaemon Messaging Server», «РЕД ОС Рабочая станция», «Альт Рабочая станция 11». Derived from vendor + the name stem before the first bracket, normalised. A line belongs to one category. Table `lines`: `line_id, title, vendor, category_id, n_offers, n_priced, price_min, is_russian, russian_source`.

```python
# app/catalog/store.py
class Catalog:
    def __init__(self, path: str): ...
    def categories(self) -> list[Category]            # only the 335 categories with offers: id, path, n_offers, n_priced, n_lines
    def search_lines(self, query: str | None = None, *, category_ids: list[int] | None = None,
                     vendor: str | None = None, russian_only: bool = False,
                     product_type: str | None = None, priced_only: bool = False,
                     limit: int = 8) -> list[LineHit]
    def lookup(self, codes: list[str]) -> list[LookupHit]   # each code: article (exact, prefix, `*` wildcard), offer id, shop URL or URL slug, or a product name
    def line_variants(self, line_id: str, family: bool = True, **slots) -> VariantMatrix   # status ok|no_match, nearest, lines_used
    def family_variants(self, family_or_line_id: str, **slots) -> VariantMatrix             # all lines of one product family
    def pick_offer(self, line_id: str, *, quantity: int | None = None, family: bool = True, **slots) -> PickResult
    def price_offer(self, offer_id: str, quantity: int | None = None) -> PickResult           # one exact offer, no widening
    def auto_pick(self, line_id: str, quantity: int | None, **slots) -> PickResult            # defaults new/12/commercial, cheapest rest
    def need_variants(self, category_ids: list[int], quantity: int | None = None, n: int = 2, text: str | None = None, **slots) -> list[PickResult]
    def family_lines(self, line_id: str) -> list[LineHit]
    def get_offer(self, offer_id: str) -> Offer | None
    def analogs(self, line_id: str, *, russian_only: bool = False, limit: int = 5) -> list[LineHit]
    def need_categories(self, text: str) -> list[NeedHit]   # needs.py: need → category ids, with the matched need title
```
- `search_lines`: FTS5 over line title, vendor, category path, level-3 product names, with Russian and Latin forms, prefix match, transliteration (касперский ↔ kaspersky, др веб ↔ dr.web, мойофис ↔ myoffice) and typo tolerance (trigram fallback). Ranking prefers lines with priced and available offers.
- `VariantMatrix`: `line`, `dimensions` (for each of edition, license_kind, term_months, org_type, band: the list of values that exist after the given slots are applied), `open_slots` (the dimensions that still split the result, in the order in which to ask), `offers` (up to 12 when the result is small), `n_offers`, `n_priced`.
- `PickResult`: `status` (`exact` | `ambiguous` | `no_match` | `no_price` | `quantity_out_of_band`), `offer`, `line_id` (the line that holds the offer, can be a family sibling), `quantity` (шт. to buy), `covers` (seats covered, None for goods), `unit_price`, `total` (Decimal, computed here), `price_unit`, `explain` (one Russian sentence for the client), `open_slots`, `nearest` (when a slot value does not exist, the values that do), and for `ambiguous`: `split_slot` (the one dimension to ask), `split_values` (≤ 6, client words), `candidates` (≤ 4 priced PickResults). Dimensions: edition, license_kind, band, term_months, support_level, support_months, purpose, arch, org_type, delivery.
- `LookupHit`: + `fuzzy` (one-typo match), `matched_code`, `line`, `price_status`; kind `offer_name` when only offer names hold the words. Look-alike Cyrillic/Latin letters are fixed on both sides.
- `russian.py`: `russian_info(vendor, category_path, params, product) -> (bool, source sentence, url)`; `is_russian` returns the first two. Sources in this order: the registry number param (source = «Запись № N в реестре российского ПО», URL `?PROD_REESTR_NUM=N`), vendor table source = «<Vendor> — российский разработчик (перечень поставщика; проверка в реестре российского ПО)», URL `?PROD_NAME=<query>`, the «(Импортозамещение)» categories of the feed, a table `russian_vendors.yaml` (about 40 vendors: name forms, registry search URL). No guess: a vendor that is not in a source is «not confirmed».
- `needs.py` + `needs.yaml`: about 40 needs in client words (защита почты, антивирус для компании, офисный пакет, ОС, резервное копирование, ВКС, САПР, СЭД, VPN, DLP, почтовый сервер, удалённый доступ, виртуализация, СУБД, …) → category ids of the feed + the clarifying questions that matter for the need. Every category id must exist in the feed (a test checks it).
Tests first (pytest, on a fixture feed built from real offers of the named lines): the band from repeated params; price unit and total; «MDaemon Standard» → `no_match` with `nearest`; identical names split by band; cut names; article fallback; Kaspersky is Russian with a source; lookup by `kl4500ra*fs`; ingest of the full feed gives 136,040 offers.

## 5. Module B: agent and API
`llm.py`: one OpenAI-compatible chat client (`LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`), tools, streaming, retries, timeout, token usage per call. Presets in `models.yaml`: OpenRouter, YandexGPT (OpenAI-compatible endpoint), GigaChat, self-hosted vLLM or Ollama. The README says which presets ran on the eval.
`loop.py`: a tool-calling loop. Max 8 steps per client turn. The model decides the next step from the tool results. No fixed order of calls.
Tools (10):
1. `catalog_search(query, category_ids?, vendor?, russian_only?, priced_only?)` → lines.
2. `lookup_list(items[] = str | {code, quantity?, slots?})` → one status per item: `priced` (code priced the exact offer), `no_price`, `candidates` (wildcard, typo: up to 4 offers, ask one question), `ambiguous` | `no_match` (a name with slots), `not_found`.
3. `line_variants(line_id, slots)` → matrix, open slots, nearest values. Skipped when the line already has an `exact` pick in the turn.
4. `pick_offer(line_id, quantity, slots)` → the exact offer, unit price, total and covers, computed by code. A repeated ambiguous call is refused; after 2 ambiguous or no_match results in a turn the tool says stop.
5. `price_offer(offer_id, quantity)` → `Catalog.price_offer`: price of one exact offer.
6. `need_variants(category_ids, quantity, slots)` → `Catalog.need_variants`: 2 priced variants of different vendors or tiers.
7. `find_analogs(line_id, russian_only)` → lines of the same class with the Russian flag and its source.
8. `kb_search(query)` → knowledge base entries with URLs + manager answers saved through the learning loop (source id `kbm:<id>`, title «ответ менеджера от <дата>»).
9. `kp_draft(items[offer_id], client?)` → PDF link. Rows come ONLY from the priced picks the server stored for the dialog; the PDF is not built when its total differs from the sum of the stored totals.
10. `handoff(reason, summary)` → manager queue; a negative reason («не требуется») is refused. The server writes the summary: need, slots, offered positions with totals, open question.
The need → category map and the category list go into the system prompt (cached part). Slots live in `memory.py`: need, product in view (from `page_url`), quantity, term, license_kind, org_type, platform, budget, legal form, chosen offers. The model updates them through its tool calls; the server keeps them per dialog and gives them back on each turn with a rolling summary of old turns.
Final answer of a turn (JSON from the model, schema checked): `{ "text": str, "cards": [offer_id], "quick_replies": [str], "sources": [source_id], "handoff": bool }`. Prices in the text only as placeholders `{{price:<id>}}`, `{{total:<id>}}`, `{{name:<id>}}`, `{{qty:<id>}}`, `{{covers:<id>}}`; the server fills them from the stored picks and the catalog.
Guards in code after the checker (one or two retries with the reason, then the server fix): at most 3 questions before the first proposal; the first proposal for a need has 2 cards of a different vendor or price; the analog question has a source; an absent value is said with «нет»; no claim of absence without a tool result; a manager promise or special terms (скидка, отсрочка, госзакупка) set `handoff`; a private person gets no legal-only card. Server fixes: list items become cards plus a status line per missing item; cards with a known quantity are priced by `price_offer`; only unpriced cards → hand-off; ambiguous question → quick replies = `split_values`. Limits: 6 model steps per turn, 25 s per turn (`TURN_DEADLINE_S`; then a partial answer with the cards found so far and a hand-off offer), 20 s per model call.
`checker.py` (code): every `cards` id came from a tool result of this dialog; the text holds no number that looks like a price, no article and no product name that is absent from the tool results; every source id exists. One retry with the error text, then a safe answer + hand-off. The server renders the cards from the catalog (name, article, price or «цена по запросу», availability, unit, total, shop URL). The model never writes a price.
Rules in code: price 0 → «цена по запросу» and a hand-off offer; `available=false` → «под заказ, срок уточнит менеджер»; phone and e-mail patterns are masked before the model call; off-topic and injection → short refusal.
Mode flag `AGENT_MODE=auto|assist`: in `assist` the answer goes to the manager screen as a draft and the manager sends it.
API (`main.py`):
- `POST /api/chat` `{dialog_id?, message, page_url?}` → SSE: `step {n, tool, args, result_summary, ms}` (the first step, n=0, also holds `dialog_id`), `answer {text, cards[], quick_replies[], sources[], kp_url?, handoff}`, `done {dialog_id, usage {calls, tokens_in, tokens_out, tokens_cached, cost_rub}, ms}`. Card fields: `offer_id, name, article, price, price_text, unit, availability, url, quantity, total, covers, buyer_note?, note?`. The rate limit uses `CF-Connecting-IP`, then the first `X-Forwarded-For` entry, only with `TRUST_PROXY=1`.
- `GET /api/dialogs/{id}` → messages, slots, steps, `masked`. Public view: client text and step args masked; raw text only with the header `X-Manager-Token`.
- Manager (header `X-Manager-Token`): `GET /api/manager/queue`, `GET /api/manager/dialogs`, `POST /api/manager/dialogs/{id}/reply` `{text?, send_draft?, close?, save_to_kb?, question?, author?}` (→ `{ok, kb_id?}`), `GET /api/manager/kb` (entries added by managers: `id, question, answer, author, date, source="manager", dialog_id`), `POST /api/manager/kp/{id}/approve`, `GET /api/manager/unanswered`, `GET /api/manager/stats` (adds `outcomes {offer, kb, clarify, handoff, refuse}`, `closed_without_manager` = dialogs that ended with an offer, a kb answer or a refusal and no hand-off, `closed_without_manager_share`, `tokens_cached`, `kb_added`).
- `GET /healthz`, static `web/`.
Logs: one JSON line per step in `var/logs/` and in `dialogs.sqlite` (tool, args, result size, ms, tokens, cost).

## 6. Module C: web
- `index.html`: a neutral demo shop page (product page mock with a real feed product, own styling, no Softline logo) + the widget. `widget.js` works on any page with one script tag and `data-api`.
- Widget: message list, streaming answer, product cards (name, article, price, availability, link «Открыть на Store»), quick-reply buttons, «Источник» links, КП download, a hand-off notice, a toggle «Шаги агента» that shows the steps of the turn.
- `manager.html`: token login, queue (hand-offs and КП drafts), dialog view with slots, summary and steps, reply box, «вопросы без ответа», stats (dialogs, closed with no manager, hand-off share, average time, cost).
- Works on a phone width. Russian UI text. No external CDN.

## 7. Module D: knowledge base and КП
- `entries.yaml`: 20+ answers for the common non-selection questions of the real requests (how to order, payment for legal entities and private persons, electronic delivery of keys, delivery terms, documents, renewal, is the price with VAT, who is the seller, resellers and marketplaces, licence for home use, public procurement), each with `source_url` on store.softline.ru or docs.softline.com and the date of reading. The text comes only from those pages. `kb.search(query, k)` = FTS5.
- Unanswered questions are logged for the manager list.
- `kp.py`: `build_kp(items, client_name, payment_terms, delivery_term, valid_until) -> path`. A4 PDF with the layout of the template: header with the Softline address block as in the template, «Куда», «Исх. № бн от <дата>», the table Артикул / Наименование / Кол-во / Цена, руб. / Сумма, руб. / В т.ч. НДС, руб., «Итого», the three condition lines, the signer block, and a clear mark «ЧЕРНОВИК. Проверяет менеджер». Decimal arithmetic. VAT cell = «уточнит менеджер» unless a VAT rule is set in `kp_config.yaml`. Cyrillic font bundled (DejaVu). Tests: sums, rounding, article fallback, text extraction of the PDF holds every item.

## 8. Module E: eval
- `eval/cases/`: (a) the customer's two scenarios; (b) 30 real requests from `data/chats`, labelled by hand with the expected line or the expected behaviour (hand-off, kb answer, clarify); (c) 15 control probes (not in feed, no price, contradiction, unknown edition, injection, off-topic, private person, list of positions, article).
- `run.py`: a simulated client (model) plays each case against the agent. Code checks: all cards exist and prices equal the feed; expected line in the cards; a question when a splitting slot is missing; at most 3 questions before the first proposal; 2 variants in scenario 2; a source for product claims; hand-off when expected. Output `eval/report.md`: pass rate per class, «stated N, correct N, wrong N, invented N», p50 and p90 time, tokens and cost per dialog, share of dialogs closed with no manager.
- A second pass over all real requests (first turn only) gives the share that the agent closes with no manager.

## 9. Non-functional
- First token under 3 s, full answer p50 under 10 s on the stand.
- Secrets only in `.env`. No task data in git.
- Docker Compose: one service + a volume. `docker compose up` after `make ingest`.
- Each module has unit tests that run with no network and no model key.
