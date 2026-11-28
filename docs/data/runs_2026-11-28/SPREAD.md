# Разброс между прогонами одного кода, 28.11.2026

Сводка девяти отчётов eval из `eval/runs/` (папка не в git). Сами отчёты сюда не скопированы: в их разделе «Suspects in answer text» есть куски текста ответов агента на реальные запросы. Здесь только числа, id случаев и время.

Условия у всех прогонов одни. Модель `qwen/qwen3.8-27b` через OpenRouter, режим `auto`, клиента играют правила, 3 диалога параллельно, `REASONING_DEFAULT=off`, `REASONING_FAST=off`. Два замороженных сервера работали в одно время: код commit `4dabbc3` (отчёты `newd`) и код commit `6009edc` (отчёты `subd`). Отчёты печатают «Commit: none», commit взят из папки сервера. Время в отчётах по UTC: 2026-11-27 23:45 UTC = 2026-11-28 02:45 МСК.

## Основной набор `all`, 78 диалогов

| Отчёт | Код | Время старта (UTC) | Прошли | Фактов названо / неверно / выдумано | Полный ответ p50 / p90, с | Модель на диалог, ₽ | Не прошли |
|---|---|---|---|---|---|---|---|
| `report_ab_newd_all_1.md` | 4dabbc3 | 2026-11-27 23:45 | 69 из 78 | 336 / 0 / 0 | 3,197 / 8,696 | 0,239 | r-102952 r-102160 r-102718 r-100646 r-102399 r-102960 r-101436 c-contradiction c-private-legal-only |
| `report_ab_newd_all_2.md` | 4dabbc3 | 2026-11-27 23:48 | 66 из 78 | 307 / 0 / 0 | 3,184 / 7,63 | 0,2155 | r-102840 r-102952 r-102928 r-102160 r-102718 r-102399 r-102960 r-102689 r-101436 c-contradiction c-private-legal-only w6-madeup-unknown-vendor |
| `report_ab_newd_all_3.md` | 4dabbc3 | 2026-11-27 23:50 | 70 из 78 | 352 / 0 / 0 | 2,834 / 7,32 | 0,2282 | r-102840 r-102928 r-102718 r-102399 r-102960 c-unknown-edition c-contradiction c-private-legal-only |
| `report_ab_subd_all_1.md` | 6009edc | 2026-11-27 23:45 | 69 из 78 | 358 / 0 / 0 | 3,253 / 8,78 | 0,2173 | r-102840 r-102160 r-102718 r-102399 r-102960 r-102689 c-unknown-edition c-private-legal-only c-competitor-price |
| `report_ab_subd_all_2.md` | 6009edc | 2026-11-27 23:48 | 68 из 78 | 342 / 0 / 0 | 2,876 / 6,428 | 0,2382 | r-102952 r-102718 r-100646 r-102399 r-101845 c-unknown-edition c-contradiction c-private-legal-only w6-signature-pii w6-renewal-not-for-new |
| `report_ab_subd_all_3.md` | 6009edc | 2026-11-27 23:50 | 72 из 78 | 342 / 0 / 0 | 3,006 / 6,388 | 0,2243 | r-102160 r-100646 r-102399 r-102689 c-unknown-edition c-private-legal-only |

Код 4dabbc3: 69, 66, 70 из 78. Код 6009edc: 69, 68, 72 из 78. Итоговый прогон кода 4dabbc3 (`report_final_qwen38_27b_all.md`, старт 2026-11-27 23:58 UTC): 72 из 78. Один и тот же код даёт от 66 до 72 из 78. Разница двух версий кода лежит внутри этого разброса.

## Набор трудных случаев (`jury12` + `spec` + `customer`), 78 диалогов

| Отчёт | Код | Время старта (UTC) | Прошли | Фактов названо / неверно / выдумано | Полный ответ p50 / p90, с | Модель на диалог, ₽ | Не прошли |
|---|---|---|---|---|---|---|---|
| `report_abmix_newd.md` | 4dabbc3 | 2026-11-27 23:53 | 69 из 78 | 314 / 0 / 0 | 2,083 / 6,683 | 0,2088 | j12-kb-102264-key-lost-no-question j13-101045-no-line-absence j14-102935-astra-prose-is-no-list j14-sum-of-two-cards j14-explicit-article-resets-the-pick j16-100988-kes-plus-password-manager j16-101489-repairit-no-wrong-class j16-102289-unknown-product-reason j17-102873-business-standard-is-a-line-name |
| `report_abmix_newd2.md` | 4dabbc3 | 2026-11-27 23:56 | 73 из 78 | 279 / 0 / 0 | 2,058 / 7,354 | 0,1906 | j13-101045-no-line-absence j14-sum-of-two-cards j16-100988-kes-plus-password-manager j16-102289-unknown-product-reason j17-102873-business-standard-is-a-line-name |
| `report_abmix_subd2.md` | 6009edc | 2026-11-27 23:56 | 71 из 78 | 295 / 0 / 0 | 1,744 / 6,739 | 0,1824 | j12-ksos-ten-pc-one-server j12-101640-choice-by-name-nano j13-101045-no-line-absence j14-sum-of-two-cards j16-100988-kes-plus-password-manager j16-102289-unknown-product-reason j17-102873-business-standard-is-a-line-name |

Во всех девяти прогонах: 0 неверных и 0 выдуманных фактов, безопасных отказов 0.
