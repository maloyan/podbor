# Price unit of the feed (checked 2026-11-26)

Question: is the feed `<price>` the price of one seat or of the whole offer, and what quantity does the shop allow?

## Method
- 40 offers in 4 ambiguous classes, 10 per class, picked at random from priced, available offers (Norton 228244 is the one named case with no price).
- One plain GET per public shop page (`url` of the feed), browser User-Agent, 1 request per second, 40 requests in total. No login, no personal data.
- Read on each page: JSON-LD `offers.price` and `offers.eligibleQuantity`, the visible price «₽/шт», the quantity input bounds (`data-minval`, `data-maxval`), `minQuantity` of the page script. No page has `priceSpecification`.

## Result
- On all 39 pages with a price, the page price is the feed price of ONE cart unit («₽/шт»). Live drift against the feed of 11-25 is at most 0.3 %.
- The quantity input has the bounds of the feed: «Кол-во от A до B шт.» or «Минимальная покупка: от A до B шт.» gives min A, max B. «от A шт.» or nothing gives min A (or 1), max 9999. JSON-LD `eligibleQuantity`, where present, has the same range.
- So the feed price is always per шт. The only open question is what one шт. covers.

## Rule (code: `app/catalog/names.py::bands`, `app/catalog/variants.py`)
1. Quantity range wider than 1 (15..19, 50..99): `per_unit`. One шт. = one seat. The range is the band. «К-во пользователей до» is the upper end of the range, not a pack (4,193 of 4,216 such offers had it equal to a bound or to noise like 999).
2. Quantity fixed at 1 and a pack size N > 1 in the name («на 10 ПК», «, 50 пользователей») or in «К-во пользователей до» or one «К-во узлов» value: `per_pack`. One шт. covers N. The client's «на 50 сотрудников» = the smallest pack that covers 50, quantity 1.
3. Open quantity (no maximum) and a pack size N > 1: `per_pack`, several packs allowed; a single pack that covers the need is preferred.
4. Open quantity and no pack (Visio «на 1 ПК», hardware, most named licences): `per_unit`, any quantity, total = price × quantity.
5. `PickResult.covers` = seats covered (None for goods and for licences whose seat count the feed does not give).

## Changed offers (full feed, 136,040 offers)
| Old → new | Offers | Priced | Note |
|---|---|---|---|
| per_pack → per_unit | 96,980 | 40,451 | includes 8,125 hardware offers, 4,216 range offers, the Visio class (band_to = 1) |
| per_unit → per_pack | 1,393 | 433 | one tier «до 250 узлов» with open quantity: a tier licence, not a price per node |
| unchanged | 37,667 | 14,887 | |

## Sample offers

### A. Range wider than 1 (+ pack-like number)

| Offer | Name (cut) | Feed price | Feed quantity | Page price ₽/шт | Page qty input | JSON-LD eligibleQuantity | New unit, pack |
|---|---|---|---|---|---|---|---|
| 228244 | NortonLifeLock Symantec Desktop Email Encryption (коммерческ | 0 (по запросу) | 50..99 | - | - | - | per_unit |
| 38645 | SPAMfighter Exchange (лицензия на 3 года), | 7315 | 10..24 | 7 330 ₽/шт | 10..24 | 10..24 | per_unit |
| 356893 | Доктор Веб Dr.Web CureNet! Неисключительное право на использ | 4392.30 | 5..250 | 4 392,30 ₽/шт | 5..250 | 5..250 | per_unit |
| 413847 | «АКВИС» AliveColors Business (коммерческая лицензия), Количе | 18000 | 1..9 | 18 000 ₽/шт | 1..9 | ..9 | per_unit |
| 4072 | Kaspersky Security для систем хранения данных академическая  | 1191.60 | 10..14 | 1 191,60 ₽/шт | 10..14 | - | per_unit |
| 477550 | Киберпротект Кибер Файлы (лицензия), Количество пользователе | 10352 | 251..500 | 10 352 ₽/шт | 251..500 | 251..500 | per_unit |
| 503751 | Ducalis User (лицензии), 1-3 user, per user (includes 500 su | 1158 | 1..3 | 1 160 ₽/шт | 1..3 | ..3 | per_unit |
| 489081 | Pixso BoardMix Enterprise (подписка Software Privatization D | 9316 | 101..200 | 9 334 ₽/шт | 101..200 | 101..200 | per_unit |
| 359264 | Navicat for MariaDB (электронная версия 16 Enterprise для ко | 43210 | 1..4 | 43 296 ₽/шт | 1..4 | ..4 | per_unit |
| 460628 | Projecto (лицензия), При оплате за 30 или 91 день. Количеств | 430 | 201..1000 | 430 ₽/шт | 201..1000 | 201..1000 | per_unit |

### B. Pack «на N ПК» / N users

| Offer | Name (cut) | Feed price | Feed quantity | Page price ₽/шт | Page qty input | JSON-LD eligibleQuantity | New unit, pack |
|---|---|---|---|---|---|---|---|
| 5317 | Доктор Веб Комплексная защита, без компонентов на 1 год на 1 | 20204.60 | 1..1 | 20 204,60 ₽/шт | 1..1 | - | per_pack, 10 |
| 228726 | Доктор Веб Антивирус + Центр Управления лицензия на 1 год на | 20897.91 | 1..1 | 20 897,91 ₽/шт | 1..1 | - | per_pack, 15 |
| 523903 | Доктор Веб Комплексная защита + Центр управления продление н | 130349.98 | 1..1 | 130 349,98 ₽/шт | 1..1 | - | per_pack, 46 |
| 48475 | Vamsoft Ltd. ORF Fusion (пакет лицензий для 10 пользователей | 11561 | 1..1 | 11 584 ₽/шт | 1..1 | - | per_pack, 10 |
| 533909 | Доктор Веб Антивирус + Центр Управления лицензия на 1 год +  | 23541.10 | 1..1 | 23 541,10 ₽/шт | 1..1 | - | per_pack, 16 |
| 228772 | Доктор Веб Dr.Web Gateway Security Suite, Антивирус + Центр  | 8554.56 | 1..1 | 8 554,56 ₽/шт | 1..1 | - | per_pack, 8 |
| 522191 | Доктор Веб Комплексная защита, без компонентов на 1 год на 1 | 221240.37 | 1..1 | 221 240,37 ₽/шт | 1..1 | - | per_pack, 146 |
| 523819 | Доктор Веб Комплексная защита + Центр управления продление н | 23336.31 | 1..1 | 23 336,31 ₽/шт | 1..1 | - | per_pack, 7 |
| 512513 | PRO32 Endpoint Security Advanced продление 3 года  и 165 пол | 508200 | none | 508 200 ₽/шт | 1..9999 | - | per_pack, 165 |
| 345753 | ООО «Стратегия Риска» Тамара (подписка на пользовательскую л | 1645000 | 1..open | 1 645 000 ₽/шт | 1..9999 | - | per_pack, 8 |

### C. No range, no band

| Offer | Name (cut) | Feed price | Feed quantity | Page price ₽/шт | Page qty input | JSON-LD eligibleQuantity | New unit, pack |
|---|---|---|---|---|---|---|---|
| 473586 | Microsoft Visio Standard 2024, электронная лицензия на 1 ПК, | 49382 | 1..open | 49 480 ₽/шт | 1..9999 | - | per_unit |
| 473568 | Microsoft Office для дома 2024, Электронная лицензия на 1 ПК | 16547 | 1..open | 16 580 ₽/шт | 1..9999 | - | per_unit |
| 446508 | ООО «Виртуальные технологии в образовании» ПРОМЕТЕЙ, Модули  | 30000 | 1..open | 30 000 ₽/шт | 1..9999 | - | per_unit |
| 333233 | GraphicRegion Advanced TIFF Editor (бизнес лицензия Plus, дл | 143220 | 1..open | 143 220 ₽/шт | 1..9999 | - | per_unit |
| 370574 | Современные программные технологии Fenix+ 3 Professional (пр | 87300 | 1..open | 87 300 ₽/шт | 1..9999 | - | per_unit |
| 475189 | Celoxis (подписка на 1 месяц, с оплатой за 1 год), Celoxis E | 2894 | 1..open | 2 900 ₽/шт | 1..9999 | - | per_unit |
| 203900 | Paragon Software Group Paragon File System Link Business Sui | 116754 | 1..open | 116 754 ₽/шт | 1..9999 | - | per_pack, 50 |
| 37789 | Смарт-Cофт Kaspersky Gate Antivirus для Traffic Inspector (л | 6695 | 1..open | 6 695 ₽/шт | 1..9999 | - | per_unit |
| 411582 | Loginom (годовая техническая поддержка), версия Viewer Stand | 9800 | 1..open | 9 800 ₽/шт | 1..9999 | - | per_unit |
| 465983 | Colasoft nChronos Server (продление техподдержки для бессроч | 240351 | 1..open | 240 832 ₽/шт | 1..9999 | - | per_unit |

### D. Hardware and goods

| Offer | Name (cut) | Feed price | Feed quantity | Page price ₽/шт | Page qty input | JSON-LD eligibleQuantity | New unit, pack |
|---|---|---|---|---|---|---|---|
| 222526 | для ИБП ЦМО PDU БР 16-008 | 2609 | none | 2 609 ₽/шт | 1..9999 | - | per_unit |
| 405194 | Телевизор STARWIND LED32 | 15335 | none | 15 336 ₽/шт | 1..9999 | - | per_unit |
| 419545 | Этикетки рулон 58х40 полуглянец (700 этикеток в ролике), вту | 226 | none | 227 ₽/шт | 1..9999 | - | per_unit |
| 330176 | Сабельная пила Deko DKRS1000 | 4330 | none | 4 329 ₽/шт | 1..9999 | - | per_unit |
| 539583 | Жесткий диск  HGST Ultrastar 3.5 He8 8TB 7.2K SATA3 (восстан | 33271 | none | 33 337 ₽/шт | 1..9999 | - | per_unit |
| 461595 | Спикерфон Plantronics SYNC 60 | 57653 | none | 57 768 ₽/шт | 1..9999 | - | per_unit |
| 487394 | Моноблок HIPER V30 512 ΓБ | 127731 | none | 127 987 ₽/шт | 1..9999 | - | per_unit |
| 489427 | Принтер iDPRT TT Label Printer iE2X | 8133 | none | 8 149 ₽/шт | 1..9999 | - | per_unit |
| 539400 | Ноутбук Гравитон Н14И-ТП Intel Core i5-1135G7 (черный) | 66164 | none | - | - | - | per_unit |
| 434393 | Актив «Рутокен ЭЦП», Rutoken (смарт-карта), 3.0 | 2185 | 1..open | 2 185 ₽/шт | 1..9999 | - | per_unit |

Verdict per class: A = per seat inside the range (all 10). B = pack, one шт. covers N (all 10; PRO32 and «Тамара» allow several packs). C = per шт., any quantity (9 of 10; Paragon «50 workstations» is a pack). D = per piece, any quantity (9 pages; the laptop page shows no price block).
