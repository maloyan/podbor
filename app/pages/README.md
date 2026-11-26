# app/pages: reader of store.softline.ru product pages

The feed gives a short description only (median 92 characters). The product page has the
delivery time, the buyer restriction, the characteristics, the edition comparison and,
on the product family page, the licensing rules. The customer allowed the agent to use
all of this at the kick-off (2026-11-26).

## Interface

```python
from app.pages import ProductPages, ProductPage, Fact, Snippet, compare_with_feed, is_allowed_url

pages = ProductPages("var/pages.sqlite")          # timeout_s=6.0, retries=1, min_interval_s=1.0
page: ProductPage | None = pages.get(url, max_age_hours=24)
page = await pages.aget(url, max_age_hours=24)    # same, with httpx.AsyncClient
page.facts() -> list[Fact]                        # {kind, text<=400, url, fetched_at}
page.answer_snippets(question, k=3) -> list[Snippet]  # {section, text, score, url}
page.model_dump(mode="json")
compare_with_feed(page, feed_price: Decimal | None) -> dict  # {agree, status, page_price, feed_price, diff_pct}
```

`get` and `aget` never raise. They return None for a refused URL, a 404, or a failed
fetch with no cached copy.

## What one call reads

1. The offer page (the feed URL). It gives: title, price per unit and «₽/шт», the total
   at the minimum quantity, JSON-LD `eligibleQuantity`, the quantity bands with their
   offer URLs, «Запросить цену», the tab «Доставка и оплата» (method and time), the
   buyer notice («Доступно только юридическим лицам и ИП»), the characteristics
   (`specs`, and «Системные требования ПО» from them), the description card, the
   «Сравнение» tab, the FAQ (JSON-LD), vendor, article, breadcrumbs.
2. The product family page = the last breadcrumb, for example
   `/kaspersky/kaspersky-endpoint-security-dlya-biznesa-rasshirennyiy/`. Its tab
   «Схемы лицензирования» (`data-tab="license"`) is `licensing_rules`; the customer
   calls it «Правила лицензирования». The offer page itself has NO licensing tab.
   The family page also fills an empty comparison table, FAQ or short description.
   Offers of one family share one cached family page.

All blocks are server-rendered HTML. No JavaScript and no XHR are needed.
Parsing uses only the standard library (`html.parser`, `app/pages/dom.py`).

## Politeness

- Plain HTTPS GET, browser-like User-Agent, no cookies kept, no query string sent, no
  personal data in requests.
- At most 1 request per second per process (one throttle shared by all instances, sync
  and async). One cold offer costs up to 2 requests (offer + family).
- Timeout 6 s total per request, 1 retry on a timeout, a network error or a 5xx.
  Optional `max_requests` cap per instance.
- Measured on 2026-11-26: the site answers in about 4 s (median), and about 1 request in
  5 takes more than 6 s. So with the default timeout, about 20 % of cold fetches fail
  and give None. Warm the cache for the demo products, or pass `timeout_s=10`.

## Cache

SQLite file (default `var/pages.sqlite`), table
`pages(url PRIMARY KEY, kind 'offer'|'family', fetched_at, status, sha256, data)`.
`data` is the parsed JSON, `sha256` is the hash of the HTML. A row younger than
`max_age_hours` is returned with no request, also in a new process. A 404 is cached as
status 404 with no data. A failed fetch returns the older row with `stale=True`.

## Allow-list

`check_url` accepts only `https://store.softline.ru/<path>`, where the path has only
`A-Z a-z 0-9 _ - . /`. It refuses other schemes, other hosts and look-alikes, IP
literals, any port (also `:443`), credentials (`user@`), backslashes, whitespace,
percent-encoding, `..` and `//`. The query and the fragment are dropped. Redirects are
followed only to URLs that pass the same check. All 136,040 feed URLs pass.

## What the pages do not give

- Licensing rules for every product: the family tab exists for 13 of 25 studied offers.
  Dr.Web «Малый бизнес», Dr.Web Gateway, Microsoft Office 2024, Visio 2024, Project CAL,
  Альт Рабочая станция, РЕД Виртуализация, КриптоПро TLS, SETERE, РБД Монитор have none.
  Hardware has no family page at all.
- A delivery time that agrees with itself. The tab «Доставка и оплата» and the
  characteristic «Особенности доставки» often differ (KES: «на почту, от 5 дней» against
  «Поставка в электронном виде. Срок доставки: от 1 рабочего дня»). `delivery_text`
  keeps both, labelled, so the agent can quote the page and not pick one.
- An article that agrees with itself. KES 4845: header and JSON-LD say `KL4867RAKDS`
  (= feed `vendorCode`), the characteristics block says `KL4867LAKDS`. `article` takes the
  header; `specs["Артикул"]` keeps the block value.
- A product-specific FAQ. The FAQ is shared across a vendor area: the KES offer page
  shows questions about Kaspersky Endpoint Security Cloud and Small Office Security.
  `answer_snippets` weights it down.
- Prices for «Запросить цену» offers, stock counts, contract prices, discounts.
- Long system requirements. Most pages give only «Операционная система: Windows». A
  few (Microsoft 365) give CPU, RAM and screen.
- `versions_compare` is a mixed bag: the offer's upsell table (this edition against one
  other product), or else the first table in the family description (a feature table
  for Р7-Офис). 6 of 25 studied offers have one.

## Tests

`tests/test_pages_parse.py`, `tests/test_pages_reader.py`, offline on 8 saved pages and
their family pages in `tests/fixtures/pages/` (gzip, fetched 2026-11-26, index in
`index.json`).
