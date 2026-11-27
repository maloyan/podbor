# Открытые модели для слабого оборудования

Что это: сводка открытых моделей для «Подбора» и требований к оборудованию. Основа: исследование от 2026-11-26; все источники прочитаны 2026-11-26.

Правило организатора от 27.11 (цитата в `docs/MODEL_CHOICE.md`): модель только с открытыми весами и открытой лицензией, облачный API разрешён. Модель стенда: Qwen3.8-27B (Apache-2.0) через облачный API; те же веса работают на своей RTX 3090 (раздел 4). Замеры eval открытых моделей 27.11: `docs/MODEL_CHOICE.md`, таблица «Открытые веса».

Метки: **измерено** = наш замер (`docs/MODEL_CHOICE.md`, раздел «Своя модель: сервер и замеры»); **чужое измерение** = замер третьей стороны, источник назван; **оценка** = наш расчёт, не замер. Наши результаты eval: только в `docs/MODEL_CHOICE.md`.

## 1. Модели, лицензии, размеры

Размер весов: сумма файлов GGUF в названном репозитории Hugging Face (десятичные ГБ). Дата чтения для всех строк: 2026-11-26.

| Модель | Лицензия | Всего / активных параметров | Веса (квант) | Источник |
|---|---|---|---|---|
| DeepSeek-V4.1-Flash | MIT | 552B + 196B Engram; 8B активных в prefill, 16B в decode | UD-Q4_K_XL 500,7 ГБ; UD-IQ1_S 233 ГБ | huggingface.co/deepseek-ai/DeepSeek-V4.1-Flash, unsloth.ai/docs/models/deepseek-v4.1-flash |
| DeepSeek-V4-Flash | MIT | 284B / 13B | UD-IQ1_S 82,5 ГБ; UD-Q4_K_XL 155,1 ГБ | huggingface.co/deepseek-ai/DeepSeek-V4-Flash |
| Qwen3.8-27B (наша) | Apache-2.0 | 27,8B, плотная | UD-Q4_K_XL 17,7; UD-Q3_K_XL 13,1; UD-Q2_K_XL 9,9 ГБ | huggingface.co/Qwen/Qwen3.8-27B |
| Qwen3.6-35B-A3B | Apache-2.0 | 35,9B / 3B | Q4_K_M 20,5-22,3; UD-Q3_K_XL 16,8 ГБ | huggingface.co/Qwen/Qwen3.6-35B-A3B |
| Qwen-AgentWorld-35B-A3B | Apache-2.0 | 35B / 3B | размер GGUF не проверен | huggingface.co/Qwen/Qwen-AgentWorld-35B-A3B |
| Gemma-4-26B-A4B | Apache-2.0 | 25,2B / 3,8B | Q4_0 14,9; UD-Q4_K_XL 17,0 ГБ | huggingface.co/google/gemma-4-26B-A4B-it, ai.google.dev/gemma/docs/gemma_4_license |
| Gemma-4-31B | Apache-2.0 | 30,7B, плотная | Q4_K_M 18,3 ГБ | huggingface.co/google/gemma-4-31B-it |
| GLM-4.7-Flash | MIT | 31,2B / около 3B | Q4_K_M 18,3; IQ4_XS 16,3 ГБ | huggingface.co/zai-org/GLM-4.7-Flash |
| GigaChat4-37B-A4B | Noncommercial License for individuals 1.0 | 38,3B / 4B | Q4_K_M 23,3 ГБ | huggingface.co/ai-sage/GigaChat4-37B-A4B |
| GigaChat3.1-10B-A1.8B | MIT | 11,5B / 1,8B | q4_K_M 6,5 ГБ | huggingface.co/ai-sage/GigaChat3.1-10B-A1.8B |
| T-lite-it-2.1 | Apache-2.0 | 8,2B, плотная | Q4_K_M 5,0 ГБ | huggingface.co/t-tech/T-lite-it-2.1 |
| T-pro-it-2.1 | Apache-2.0 | 32,8B, плотная | Q4_K_M 19,8 ГБ | huggingface.co/t-tech/T-pro-it-2.1 |
| YandexGPT-5-Lite-8B-instruct | лицензия Yandex | 8,0B, плотная; контекст 32k | Q4_K_M 4,9 ГБ | huggingface.co/yandex/YandexGPT-5-Lite-8B-instruct |
| Nemotron 3 Nano 30B-A3B | NVIDIA Nemotron Open Model License | 31,6B / 3,5B | Q4_K_M 24,6 ГБ | nvidia.com/en-us/agreements/enterprise-software/nvidia-nemotron-open-model-license/ |
| Nemotron 3.5 Lightning | OpenMDW-1.1 | 30B / 3B | Q4_0 20,1 ГБ | huggingface.co/nvidia/NVIDIA-Nemotron-3.5-Lightning-30B-A3B-BF16 |
| LFM2.5-24B-A2B | LFM Open License v1.0 | 24,0B / 2,45B | Q4_K_M 14,5 ГБ | huggingface.co/LiquidAI/LFM2.5-24B-A2B |

Nemotron 3 Nano и 3.5 Lightning: в списке языков нет русского (карточки моделей).

## 2. Где модель помещается

Правило исследования: «помещается» = веса Q4 GGUF плюс 2-4 ГБ KV-кэша.

| Машина | Что помещается |
|---|---|
| ПК без GPU, 32 ГБ ОЗУ | MoE с 2-4B активных (Qwen3.6-35B-A3B, Gemma-4-26B-A4B, GigaChat3.1-10B-A1.8B). Плотная 27B помещается, но медленная |
| GPU 12-16 ГБ | 16 ГБ: Qwen3.6-35B-A3B в IQ3 целиком, Gemma-4-26B-A4B в IQ4_XS, Qwen3.8-27B только в Q3. 12 ГБ: MoE с выносом экспертов в ОЗУ (`--n-cpu-moe`), Qwen3.8-27B только в Q2 |
| Одна GPU 24 ГБ (RTX 3090) | все модели до 35B в Q4, в том числе Qwen3.8-27B UD-Q4_K_XL (наш сервер, **измерено**) |

## 3. Почему DeepSeek V4 Flash и V4.1 Flash не идут на слабой машине

- V4-Flash: самый малый GGUF 82,5 ГБ, Q4 155,1 ГБ. Он не помещается ни в одну потребительскую GPU и ни в ПК с 32 ГБ. **Чужое измерение:** 28-33 ток/с на Mac M5 Max 128 ГБ, q2-q4, движок `ds4` (github.com/stared/benching-local-llms-on-apple-silicon).
- V4.1-Flash: Q4 GGUF 500,7 ГБ; 1-битной версии нужно 128-145 ГБ памяти (unsloth.ai/docs/models/deepseek-v4.1-flash). Основная ветка llama.cpp её не загружает, Unsloth использует PR #30817.
- Вывод исследования: качество DeepSeek доступно только через облачный API или сервер с 256 ГБ+ ОЗУ. Облачный API правило организатора разрешает, но перенести модель на сервер заказчика с одной GPU нельзя, а данные клиентов магазину лучше держать в своём контуре.

## 4. Почему модель стенда и своего сервера — Qwen3.8-27B на 24 ГБ

Источник: MERA Text 2.0 (mera.a-ai.ru/en/text/leaderboard). Задача GorillaHard = диалоги с вызовом инструментов на русском (mera.a-ai.ru/en/text/submits/2.0/200).

| Модель | MERA общий | Agentic | GorillaHard |
|---|---|---|---|
| Qwen3.8-27B | 0,394 | 0,476 | **0,738** (2-е место из 54) |
| Qwen-AgentWorld-35B-A3B | 0,468 | 0,565 | 0,629 |
| Qwen3.6-35B-A3B | 0,391 | 0,360 | 0,447 |
| Gemma-4-31B (без рассуждения) | 0,369 | 0,184 | 0,275 |
| T-pro-it-2.1 | 0,196 | 0,053 | 0,201 |
| Gemma-4-26B-A4B (без рассуждения) | 0,279 | 0,103 | 0,189 |
| T-lite-it-2.1 | 0,130 | 0,040 | 0,124 |
| DeepSeek-V4.1-Flash (не помещается) | 0,581 | 0,813 | 0,687 |

- Qwen3.8-27B выше всех открытых моделей, которые помещаются в 24 ГБ. Её слабые места на MERA: задачи на культуру и рассуждение, не вызовы инструментов.
- Быстрые MoE (Qwen3.6-35B-A3B) теряют качество вызовов инструментов на русском.
- Скорость Qwen3.8-27B на нашей RTX 3090 (**измерено**): холодный промпт 1 190 ток/с, генерация p50 36 ток/с, 4,1 вызова модели на реплику. Полные замеры: `docs/MODEL_CHOICE.md`.

## 5. GPU 12-16 ГБ и офисный ПК без GPU

Формула (**оценка**): вызов = новые токены промпта / скорость промпта + токены выхода / скорость генерации; реплика = 2 вызова; 414 новых токенов и 87 токенов выхода (наша медиана). Время инструментов не входит.

| Машина и модель | Скорость, основа | Реплика |
|---|---|---|
| 16 ГБ, Qwen3.6-35B-A3B UD-IQ3_XXS | **чужое измерение:** 147,5 ток/с генерации на RTX 4080 16 ГБ (glukhov.org/llm-performance/benchmarks/best-llm-on-16gb-vram-gpu/); RTX 4060 Ti около 60 ток/с (**оценка**) | около 3,8 с (**оценка**, 4060 Ti) |
| 16 ГБ, Qwen3.8-27B UD-Q3_K_XL + MTP | **чужое измерение:** плотная 27B IQ3 45 ток/с на RTX 4080 (тот же источник, Qwen3.5-27B); 4060 Ti около 30 ток/с с MTP (**оценка**) | около 7,4 с (**оценка**) |
| 12 ГБ RTX 3060, Qwen3.6-35B-A3B q4_K_M с выносом | **чужое измерение**, низкая надёжность: промпт 240, генерация 18-26 ток/с (specpicks.com/reviews/qwen36-35b-a3b-vs-gemma4-26b-a4b-12gb-rtx-3060-2026) | около 11,4 с (**оценка**) |
| ПК без GPU, 32 ГБ, Qwen3.6-35B-A3B Q4_K_M | **чужое измерение** на других CPU: сервер AmpereOne 90 / 7,5 ток/с (community.amperecomputing.com/t/qwen3-5-35b-a3b-benchmarks-on-ampereone/3336), плата Radxa Orion 23 / 16 ток/с для Qwen3-30B-A3B (forum.radxa.com/t/llama-cpp-benchmarks/27813) | около 26 с; холодный префикс 13,3 тыс. токенов около 3 мин (**оценка**) |

- Замера промпта на CPU для MoE с 3B активных на обычном 6-8-ядерном ПК источники не дают. Перед обещанием: `llama-bench -m <gguf> -ngl 0 -p 512,4096 -n 128` на реальной машине.
- Вывод исследования: офисный ПК без GPU не даёт 10 с на реплику при приемлемых вызовах инструментов на русском.

## 6. Рычаги скорости, ещё не применённые у нас

Флаги из README сервера llama.cpp (raw.githubusercontent.com/ggml-org/llama.cpp/master/tools/server/README.md).

| Рычаг | Основа | Статус |
|---|---|---|
| MTP speculative decoding: `--spec-type draft-mtp --spec-draft-n-max 2` | **чужое измерение:** Qwen3.8-27B UD-Q4_K_XL на RTX 3090, 41,55 → 66,39 ток/с (+59,8 %), с `-c 8192` (hackmd.io/@thc1006/qwen3-8-27b-speculative-decoding-rtx-3090) | не измерено у нас; доля принятых токенов на наших русских JSON-ответах неизвестна |
| 2 вызова модели на реплику вместо 4,1 | замер 4,1 из прогона `79b612b`; сейчас код ограничивает реплику `TURN_MAX_CALLS` (по умолчанию 4, `app/agent/loop.py`) | не измерено у нас; с MTP около 3,9 с на реплику (**оценка**) |
| Один слот `-np 1` | 4 слота делят 32 768 ячеек; при 3 параллельных запросах HTTP 500 (**измерено**); issue #32568: параллельные слоты теряют кэш общего системного промпта | не измерено у нас |
| Кэш промпта в ОЗУ и на диске: `--cache-ram 16384 --cache-idle-slots`, `--slot-save-path` | README llama.cpp | не измерено у нас |

## 7. Лицензии для российской компании

- Коммерческое использование разрешено, территориальных ограничений нет: Qwen3.6 / 3.8, Gemma 4, Mistral Small 4, T-lite / T-pro 2.1 (Apache-2.0); DeepSeek V4 / V4.1, GLM, GigaChat 3.1 Lightning (MIT); Nemotron 3.5 Lightning (OpenMDW-1.1, raw.githubusercontent.com/OpenMDW/OpenMDW/refs/heads/main/1.1/LICENSE.OpenMDW-1.1).
- С условием: YandexGPT-5-Lite: выше 10 млн токенов выхода в месяц пользователь обязан связаться с Yandex в течение 30 дней, иначе лицензия прекращается. LFM: коммерческое использование только для компаний с выручкой до $10 млн в год (LICENSE §5).
- Риск: Nemotron 3 Nano, лицензия NVIDIA, §10: соблюдать правила США EAR и OFAC об ограничениях «destinations, end-users and end-use». Перед использованием нужен юрист.
- Запрещено компании: GigaChat4-37B-A4B. Лицензия: «Using the model … to generate outputs for commercial purposes is prohibited»; запрещено и использование государственными и образовательными учреждениями.
