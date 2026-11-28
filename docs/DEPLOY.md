# Развёртывание «Подбора»

Один контейнер запускает приложение FastAPI на порту 8080. Docker Compose публикует его на хосте как `127.0.0.1:8791`.
Каталог, диалоги и файлы КП лежат в `var/` на хосте, фид — в `data/`. Секреты — только в `.env`. В образе нет `.env`, `var/`, `data/` и `.venv`.
Версия Python: 3.12 (`.python-version`, образ `python:3.12-slim`, `pyproject.toml` требует `>=3.12`).

## 1. Запуск с нуля

Скопируйте репозиторий на сервер и работайте в его папке.

```bash
cd /path/to/podbor
cp .env.example .env
chmod 600 .env
```

Задайте в `.env`:

- `LLM_API_KEY`: ключ провайдера модели.
- `MANAGER_TOKEN`: новое случайное значение (правило в разделе 2).
- `RATE_LIMIT_PER_MIN`, `RATE_LIMIT_PER_DAY`: лимиты сообщений на IP клиента. По умолчанию 10 и 300. Публичный стенд: 20 и 400.

Случайный токен:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(15))"
```

Данные задачи в `data/`:

```bash
mkdir -p data var/logs var/kp
cp /path/to/feed.xml data/feed.xml            # фид YML, обычный XML
cp /path/to/kp_template.pdf data/kp_template.pdf
```

Соберите образ и каталог внутри контейнера (около 40 с, около 350 МБ SQLite):

```bash
docker compose build
docker compose run --rm --no-deps app python -m app.catalog.ingest data/feed.xml var/catalog.sqlite
```

Запустите стенд и проверьте его:

```bash
docker compose up -d
curl -s http://127.0.0.1:8791/healthz
```

Ответ должен содержать `"wiring":{"catalog":"real","kb":"real","kp":"real"}`.

Поля `GET /healthz` (`app/api/main.py`, функция `healthz`):

| Поле | Что значит |
|---|---|
| `ok` | `true`, если процесс отвечает |
| `model` | имя модели основного провайдера |
| `mode` | режим агента: `auto` или `assist` (`AGENT_MODE`) |
| `wiring` | что подключено: `catalog`, `kb`, `kp`, `pages` (`real`, `fake` или `off`) |
| `manager` | `on` или `off`: включён ли экран менеджера (раздел 2) |
| `llm_chain` | есть, если модель стоит за цепочкой или за очередью (раздел 3): `providers` (для каждого `name`, `model`, `down`, `down_for_s`, `in_flight`, `waiting`, `max_parallel`), `down` (список недоступных), `ttl_s` |

`in_flight` — вызовов модели, которые идут сейчас, `waiting` — вызовов в очереди, `max_parallel` — предел очереди (0 = без предела).

Страницы:

- `http://127.0.0.1:8791/`: демо-страница магазина с виджетом;
- `http://127.0.0.1:8791/manager.html`: экран менеджера, спрашивает `MANAGER_TOKEN`.

Другой порт хоста: задайте `HOST_PORT` в shell или в `.env` рядом с `docker-compose.yml` до `docker compose up`.
Пользователь контейнера имеет UID 1000. Если владелец `var/` на хосте другой, соберите так: `UID=$(id -u) GID=$(id -g) docker compose build`.

## 2. Безопасность стенда

- **Токен менеджера.** Экран менеджера и `/api/manager/*` принимают заголовок `X-Manager-Token`. Если `MANAGER_TOKEN` пустой, короче 8 знаков или из списка слабых (`change-me`, `changeme`, `manager`, `password`, `secret`), экран выключен: ответ 503 «экран менеджера выключен». При старте с таким токеном приложение пишет предупреждение в лог, а `/healthz` показывает `"manager": "off"`. Сравнение токена идёт за постоянное время (`app/api/manager.py`). Токен менеджера открывает любой диалог и любой КП без ключа диалога и показывает текст клиента без маски. Жюри и внешним людям давайте отдельный токен, не рабочий.
- **Реверс-прокси.** Лимиты считаются по IP клиента. За прокси или туннелем (nginx, Cloudflare Tunnel) задайте `TRUST_PROXY=1`: тогда приложение берёт IP из `CF-Connecting-IP`, иначе из первого адреса `X-Forwarded-For`. Без прокси оставьте переменную пустой: эти заголовки легко подделать, и клиент обойдёт лимит (`client_ip` в `app/api/main.py`).
- **Id и ключ диалога.** Сервер сам даёт id нового диалога: 128 случайных бит (32 hex). Id, который прислал клиент, сервер не берёт. Каждый диалог получает свой случайный ключ (`app/agent/memory.py`, `create`). Первый поток ответа отдаёт ключ виджету. Запись в существующий диалог (`/api/chat`, кнопка оператора) и чтение (`GET /api/dialogs/{id}`) требуют ключ в теле, в `?key=` или в заголовке `X-Dialog-Key`. `DIALOG_KEY_STRICT` по умолчанию 1: запрос без ключа получает отказ. Значение 0 — только для старых тестов. Неверный ключ и чужой id дают один и тот же ответ 403, поэтому id нельзя подобрать перебором (`key_allows` в `app/api/main.py`).
- **Ссылки на КП.** Id файла КП — 128 случайных бит. Ссылка, которую сервер даёт виджету и экрану менеджера, несёт подпись `?t=`: HMAC-SHA256 от id КП на ключе диалога, 128 бит (`kp_token` в `app/agent/memory.py`). `GET /kp/{id}.pdf` отдаёт файл только с этой подписью, с ключом диалога-владельца или с токеном менеджера. Всё остальное получает один и тот же ответ 403: по ответу нельзя узнать, есть ли файл. Лимит запросов к файлам КП на IP: `KP_RATE_LIMIT_PER_MIN` (по умолчанию 30) и `KP_RATE_LIMIT_PER_DAY` (по умолчанию 1000), сверх лимита ответ 429.
- **Реквизиты.** ИНН, КПП и название компании код читает из исходной реплики клиента или из формы и хранит в таблице `kp_customer` базы диалогов. В модель они не уходят (`app/api/kp_customer.py`).
- **Длина сообщения.** `MAX_MESSAGE_CHARS`, по умолчанию 2000.

## 3. Модель и цепочка провайдеров

Модель стенда: Qwen3.8-27B (открытые веса, Apache-2.0) через облачный API OpenRouter: `LLM_MODEL=qwen/qwen3.8-27b`. На стенде скрытое рассуждение модели выключено (`REASONING_DEFAULT=off`, `REASONING_FAST=off`; по умолчанию в docker-compose и `.env.example`). В коде цикла значение по умолчанию `low`: с ним шли сравнение моделей и разбор 495 обращений. Переменная `LLM_REASONING` действует только там, где цикл не передаёт своё значение. Почему `off`: `docs/MODEL_CHOICE.md`, раздел «Рассуждение: замер». Правило организатора от 27.11 разрешает только модели с открытыми весами, поэтому закрытых моделей на стенде нет (цитата правила: `docs/MODEL_CHOICE.md`).

Основной провайдер задаёт `LLM_PROVIDER`: пусто = OpenAI-совместимый API (`LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`), `llamacpp` = свой сервер llama.cpp с теми же весами Qwen3.8-27B (раздел 7). `gigachat` = GigaChat (ключ `GIGACHAT_AUTH_KEY`): адаптер остался в коде, но у GigaChat закрытые веса, и правилу хакатона он не отвечает. Все переменные: `docs/MODEL_CHOICE.md`, раздел «Как переключить».

**Где работает модель: облачный API или свой контур.** Персональные данные маскируются до любого вызова модели в обоих вариантах (`app/agent/pii.py`). Когда данные не должны уходить из контура магазина, заказчик ставит те же веса на свой сервер: `LLM_PROVIDER=llamacpp` основным провайдером, или облачный API основным и `LLM_FALLBACKS=llamacpp` запасным (цепочка ниже).

**Контур модели на диалог** (`app/agent/llm_contour.py`, `DEFAULT_CONTOUR`). В коде есть второй контур на диалог: клиент выбирает его в шапке чата при первой реплике, и диалог остаётся в нём до конца, без перехода к модели первого контура даже при сбое. Сейчас второй контур подключает только GigaChat и включается ключом `GIGACHAT_AUTH_KEY`. На стенде второй контур не настроен (`GET /healthz`, поле `contours`: один `cloud`), и виджет переключатель не показывает. Второй контур с другой моделью (например, те же веса Qwen на своём сервере рядом с облачным API) потребует правки `app/agent/llm_contour.py`; это вариант поставки, на стенде его нет.

**Цепочка провайдеров** (`app/agent/failover.py`, `make_llm()` в `app/agent/llm_gigachat.py`):

| Переменная | По умолчанию | Что делает |
|---|---|---|
| `LLM_FALLBACKS` | пусто (цепочки нет) | запасные провайдеры по порядку через запятую: `llamacpp`, `openrouter` (и `gigachat`, он закрытый: не для хакатона) |
| `LLM_DOWN_TTL_S` | 120 | на сколько секунд провайдер помечается недоступным после сбоя |
| `LLM_CHAIN_RETRIES` | 1 | повторов основного провайдера внутри цепочки (следующий провайдер и есть повтор) |

Сбой провайдера: HTTP 401, 402, 403, 429, 5xx, ошибка соединения или таймаут, ответ без вариантов. Тогда тот же вызов сразу идёт к следующему провайдеру, а сбойный пропускается до конца `LLM_DOWN_TTL_S`. Ошибка нашего запроса (HTTP 400) не переключает провайдера. Запасной провайдер читает только свои переменные: `GIGACHAT_*`; `LLAMACPP_BASE_URL`, `LLAMACPP_API_KEY`, `LLAMACPP_MODEL`; `OPENROUTER_BASE_URL`, `OPENROUTER_API_KEY`, `OPENROUTER_MODEL`. Состояние цепочки видно в `GET /healthz`, поле `llm_chain`: провайдеры, кто помечен недоступным и на сколько секунд.

**Режим «только код».** Если недоступна вся цепочка или очередь не успевает к сроку реплики, агент отвечает без модели. Слоты диалога сохраняются. Код задаёт уточняющие вопросы по одному, показывает 2 варианта из каталога с ценой из фида, отвечает на «а есть ли российский аналог?» со ссылкой на реестр, собирает черновик КП после согласия клиента и принимает реквизиты из реплики. Свободный вопрос, на который код не знает ответа, уходит менеджеру с кодом `model_unavailable` и низкой уверенностью. Режим включается сам, переменной не требует (`_degraded` в `app/agent/loop.py`; тест сценария владельца без модели: `tests/test_agent_wave7.py::test_code_only_owner_scenario_end_to_end`).

**Очередь к модели** (`app/agent/gate.py`). Каждый провайдер цепочки стоит за своей очередью FIFO. Очередь пропускает к провайдеру не больше `max_parallel` вызовов, остальные ждут по порядку.

| Переменная | По умолчанию | Что делает |
|---|---|---|
| `LLAMACPP_MAX_PARALLEL` | 1 | предел параллельных вызовов своей модели (`llamacpp`); ставьте равным `--parallel` сервера |
| `LLM_MAX_PARALLEL` | 0 (без предела) | то же для облачных провайдеров (OpenRouter, OpenAI-совместимый API, GigaChat) |
| `LLM_QUEUE_MIN_CALL_S` | 1.0 | сколько секунд нужно одному вызову; ожидание в очереди кончается за это время до срока реплики |
| `LLM_CONNECT_TIMEOUT_S` | 2 | таймаут соединения с провайдером: мёртвый адрес отпадает за 2 с, а не за весь таймаут вызова (`app/agent/llm.py`) |
| `LLM_CALL_TIMEOUT_S` | 10 | таймаут одного вызова модели |
| `TURN_DEADLINE_S` | 16 | срок всей реплики |

Как работает очередь:

- Ожидание в очереди не входит в таймаут вызова `LLM_CALL_TIMEOUT_S`. Таймаут вызова идёт с момента, когда слот свободен. Ожидание входит в срок реплики `TURN_DEADLINE_S`.
- Пока вызов ждёт, виджет показывает шаг «В очереди к модели: перед вами N». N — вызовы, которые идут сейчас, плюс вызовы раньше в очереди.
- Если ожидание выйдет за срок реплики, очередь сразу прекращает ожидание (`QueueTimeout`). Это не сбой провайдера: цепочка не помечает его недоступным. Вызов идёт к следующему провайдеру, если он есть. Иначе реплику отвечает код (режим «только код»), а не голая передача менеджеру.
- Своя модель отвечает HTTP 429 или 503, когда её слот занят. Клиент llama.cpp считает это «занят», а не «недоступен»: повторяет через 1, 2, 4 с до срока реплики (`busy_wait` в `app/agent/llm_local.py`).
- Без цепочки (`LLM_FALLBACKS` пусто) и с пределом 0 очереди нет: вызов идёт к провайдеру сразу. У GigaChat есть ещё свой семафор клиента на `GIGACHAT_CONCURRENCY` запросов (по умолчанию 1).
- Состояние очереди видно в `/healthz`, поле `llm_chain`: `in_flight`, `waiting`, `max_parallel` для каждого провайдера.

Тесты очереди: `tests/test_agent_gate.py` (порядок FIFO, ожидание вне таймаута вызова, переход к коду у срока реплики, занятый сервер 503, короткий таймаут соединения). Оценка по нагрузкам: `docs/PILOT.md`, «Пропускная способность».

Смена модели:

```bash
nano .env                       # LLM_PROVIDER, LLM_BASE_URL, LLM_API_KEY, LLM_MODEL, REASONING_DEFAULT
docker compose up -d            # пересоздаёт контейнер с новым окружением
curl -s http://127.0.0.1:8791/healthz   # поле "model" показывает новое имя
```

`app/agent/models.yaml` хранит пресеты: адрес, имя модели, цены за 1 млн токенов, признак проверки. Приложение берёт модель из `LLM_MODEL`, пресет ему не нужен; цену Qwen3.8-27B на OpenRouter для расчёта стоимости хранит `tools/cost_sheet.py` (`TOOL_PRESETS`, с источником и датой). Правка `models.yaml`, `app/catalog/needs.yaml`, `app/catalog/russian_vendors.yaml` или `app/kb/entries.yaml` — правка кода, после неё `docker compose up -d --build`.

## 4. Ежедневное обновление фида

Живой фид: `https://store.softline.ru/feeds/Mindbox.yml.gz` (адрес назвал организатор в чате задачи 26.11.2026; он стоит по умолчанию в `app/catalog/refresh.py`). Старый адрес `https://store.softline.ru/feeds/Softline.yml.gz` тоже отвечает; передайте его через `--url`, если основной не работает. Фид — весь каталог, магазин обновляет его несколько раз в день, одного обновления в сутки достаточно.

Шаги команды:

1. Скачивает фид во временный файл (User-Agent браузера, таймаут, предел размера).
2. Распаковывает, если байты в gzip; обычный XML тоже подходит.
3. Строит новый каталог во временном файле.
4. Проверяет новый каталог: схема, больше 50 000 предложений, не меньше 20 000 с ценой, число предложений в пределах ±30 % от текущего.
5. Сохраняет текущий файл как `var/catalog.prev.sqlite` и переименовывает новый в `var/catalog.sqlite`.
6. Пишет одну строку JSON в `var/logs/refresh.log`: счётчики, дата фида, время, ошибка, если была.

При неудачной проверке остаётся текущий каталог, код выхода 1. Приложение раз в минуту проверяет файл каталога и само открывает новый, перезапуск не нужен. Список категорий в системном промпте берётся при старте процесса: после большой смены категорий перезапустите контейнер.

Вручную:

```bash
docker compose exec -T app python -m app.catalog.refresh
tail -1 var/logs/refresh.log
```

Каждый день в 04:30 по cron (`crontab -e`):

```cron
30 4 * * * cd /path/to/podbor && docker compose exec -T app python -m app.catalog.refresh >> var/logs/refresh.cron.log 2>&1
```

Откат к прежнему каталогу:

```bash
cp var/catalog.prev.sqlite var/catalog.sqlite.tmp && mv var/catalog.sqlite.tmp var/catalog.sqlite
```

Без Docker: `make refresh`.

<!-- DEPLOY_FEED -->
Замер одного обновления на живом фиде (измерено 27.11.2026, `docs/data/feed_refresh_2026-11-27.json`): скачивание 1,6 с (291,6 МБ), разбор фида и проверки 43,6 с, пик памяти около 242 МБ; за сутки изменилось 22 362 цен. Это один замер, не серия.
<!-- /DEPLOY_FEED -->

Стенд хакатона до 28.11.2026 обновлял каталог сам раз в сутки (`FEED_REFRESH_EVERY_H=24`, планировщик внутри приложения, `app/api/catalog_ops.py`). С 28.11 на неделю проверки жюри обновление на стенде выключено (`FEED_REFRESH_EVERY_H=0`), каталог собран из фида задачи от 25.11.2026 (136 040 позиций): цены на стенде совпадают с ценами в руководстве жюри и в видео. В пилоте обновление включается одной переменной; строку cron рядом с ним не добавляйте: два обновления подряд не нужны.

## 5. Оповещения

`tools/alert.py` (только стандартная библиотека, запускается системным `python3` на хосте) опрашивает `/healthz` и печатает одну строку с кодом выхода 1, если:

- сервис не ответил 200 с `"ok": true` за `--timeout` секунд (`DOWN`);
- цепочка провайдеров пометила провайдера недоступным (`PROVIDER DOWN`, отдельно сказано, если недоступны все);
- каталог старше `--max-feed-age-h` часов (`FEED OLD`). Возраст берётся из строки `refreshed_at` таблицы `meta` каталога, которую пишет `make refresh`, иначе из времени файла.

Проверка раз в 5 минут; строку сбоя отправьте любым способом (почта cron, Telegram-бот магазина):

```cron
*/5 * * * * cd /path/to/podbor && python3 tools/alert.py --url http://127.0.0.1:8791/healthz --catalog var/catalog.sqlite --max-feed-age-h 30 >> var/logs/alert.log 2>&1 || tail -1 var/logs/alert.log | mail -s "podbor alert" ops@example.ru
```

`--max-feed-age-h 30` = суточное обновление плюс 6 часов запаса. На стенде хакатона (фид задачи без обновления) флаг не ставьте. Тесты: `uv run pytest -q tools/test_alert.py`.

## 6. Логи и хранение диалогов

- `var/dialogs.sqlite`: все диалоги, шаги, очередь менеджера, ответы менеджеров для базы знаний, реквизиты КП. Исходный текст клиента хранится только здесь.
- `var/logs/steps.jsonl`: шаги агента; `var/logs/refresh.log`: обновления фида.

**Ротация лога шагов.** Приложение само ротирует `var/logs/steps.jsonl` по размеру (`RotatingFileHandler`, `_step_logger` в `app/agent/loop.py`; тест `tests/test_ops_wave7.py::test_step_log_rotates_by_size`):

| Переменная | По умолчанию | Что делает |
|---|---|---|
| `STEP_LOG_MAX_MB` | 20 | размер файла в МБ, после которого начинается новый файл |
| `STEP_LOG_BACKUPS` | 5 | сколько старых файлов хранить (`steps.jsonl.1` … `steps.jsonl.5`) |

С этими значениями лог шагов занимает не больше 120 МБ.

**Срок хранения диалогов.** `DIALOG_RETENTION_DAYS` задаёт срок в днях, по умолчанию 0 = хранить всё. Срок задаёт магазин по своей политике персональных данных. Возраст диалога считается от его последней активности. Команда удаляет старые диалоги вместе с сообщениями, шагами, строками и файлами КП, реквизитами и неотвеченными вопросами (`app/api/purge.py`; тесты `tests/test_ops_wave7.py::test_purge_deletes_old_dialogs_kp_files_and_requisites`, `::test_purge_zero_days_keeps_everything`). Приложение запускает её один раз при старте. Для ежедневной очистки — cron:

```bash
docker compose exec -T app python -m app.api.purge              # срок из DIALOG_RETENTION_DAYS
docker compose exec -T app python -m app.api.purge --days 30    # срок явно
```

```cron
15 3 * * * cd /path/to/podbor && docker compose exec -T app python -m app.api.purge >> var/logs/purge.log 2>&1
```

Команда печатает число удалённых диалогов и файлов КП. Лог шагов `steps.jsonl` очистка не трогает: его объём ограничивает ротация. Резервные копии из раздела 9 очистка не трогает: их срок задаёт строка `find ... -mtime +14` там.

**Остальные логи.** `refresh.log`, `alert.log` и логи cron приложение не ротирует. Пример ротации на хосте (`/etc/logrotate.d/podbor`):

```
/path/to/podbor/var/logs/*.log {
    weekly
    rotate 8
    compress
    copytruncate
    missingok
}
```

## 7. Сервер своей модели (llama.cpp, Qwen3.8-27B)

Проверено на одной NVIDIA RTX 3090 24 ГБ (замеры: `docs/MODEL_CHOICE.md`, «Своя модель: сервер и замеры»).

- Веса: `Qwen3.8-27B-UD-Q4_K_XL.gguf` (Q4). Сервер на карте занимает 19,1 ГБ, нужна карта 24 ГБ.
- Что нужно адаптеру (`app/agent/llm_local.py`): OpenAI-совместимый `/v1/chat/completions` с вызовом инструментов (`--jinja`); адаптер сам шлёт в каждом запросе `chat_template_kwargs: {"enable_thinking": false}` (мышление выключено) и `cache_prompt: true` (кэш промпта слота) и убирает блок `<think>`, если сервер его вернул. Контекст 32 768: промпт диалога 13-18 тыс. токенов. Ключ API: `--api-key`.
- Слоты. Слоты llama.cpp делят один кэш на `-c` ячеек. С 4 слотами на 32 768 три параллельных запроса падают с HTTP 500 «Context size has been exceeded» (замер). Поэтому `--parallel 1`: карта ведёт 1 реплику за раз. Остальные вызовы ждут в очереди приложения (`LLAMACPP_MAX_PARALLEL`, по умолчанию 1, раздел 3) и не доходят до сервера, пока слот занят. Сколько карт нужно при каждой нагрузке: `docs/ECONOMICS.md`, раздел I. Проверенный запуск шёл с 4 слотами по умолчанию; запуск с `--parallel 1` мы не проверяли.

```bash
docker run -d --name podbor-llm --restart unless-stopped --gpus all \
  -p 127.0.0.1:8080:8080 -v /srv/models:/models \
  ghcr.io/ggml-org/llama.cpp:server-cuda \
  -m /models/Qwen3.8-27B-UD-Q4_K_XL.gguf --host 0.0.0.0 --port 8080 \
  -ngl 99 -fa on -c 32768 -ctk q8_0 -ctv q8_0 --jinja --parallel 1 \
  --api-key "$LLAMACPP_API_KEY"
```

Для работы закрепите тег образа (`server-cuda` — плавающий тег). Проверка: `curl -s -H "Authorization: Bearer $LLAMACPP_API_KEY" http://127.0.0.1:8080/v1/models`.

`.env` приложения, своя модель как основная (значения как в `tools/run_qwen.sh`):

```
LLM_PROVIDER=llamacpp
LLM_BASE_URL=http://<сервер>:8080/v1
LLM_API_KEY=<тот же --api-key>
LLM_MODEL=/models/Qwen3.8-27B-UD-Q4_K_XL.gguf
LLM_CALL_TIMEOUT_S=45
TURN_DEADLINE_S=60
TURN_MODEL_BUDGET_S=50
LLAMACPP_MAX_PARALLEL=1
```

Как запасной провайдер: `LLM_FALLBACKS=llamacpp` и `LLAMACPP_BASE_URL`, `LLAMACPP_API_KEY`, `LLAMACPP_MODEL`. Если сервер запущен с `--parallel 2`, поставьте `LLAMACPP_MAX_PARALLEL=2`.

## 8. Состав стенда

```
podbor/
  .env                  секреты и лимиты, права 600, нет в git и в образе
  docker-compose.yml    один сервис "app", restart unless-stopped, 127.0.0.1:8791 -> 8080
  Dockerfile            python:3.12-slim + uv, пользователь "app" без root, healthcheck на /healthz
  data/                 feed.xml, kp_template.pdf (bind mount, читает ingest)
  var/                  bind mount, пишет приложение
    catalog.sqlite      каталог (ingest или refresh)
    catalog.prev.sqlite прежний каталог после обновления
    dialogs.sqlite      диалоги, шаги, очередь менеджера, ответы для базы знаний
    kp/                 PDF КП
    logs/               steps.jsonl (+ steps.jsonl.1..5), refresh.log, alert.log, purge.log
```

Публичный адрес требует реверс-прокси или туннеля перед `127.0.0.1:8791` и `TRUST_PROXY=1` (раздел 2).

```bash
docker compose ps
docker compose logs -f --tail 100 app
docker stats --no-stream podbor-app-1
docker compose restart
```

## 9. Резервная копия диалогов

Команда `.backup` SQLite даёт целостную копию, пока приложение работает.

```bash
mkdir -p backup
sqlite3 var/dialogs.sqlite ".backup backup/dialogs-$(date +%F).sqlite"
```

Если на хосте нет `sqlite3`, через контейнер:

```bash
docker compose exec -T app python -c "import sqlite3; s=sqlite3.connect('var/dialogs.sqlite'); d=sqlite3.connect('var/dialogs.backup.sqlite'); s.backup(d)"
mv var/dialogs.backup.sqlite backup/dialogs-$(date +%F).sqlite
```

Каждый день по cron, хранить 14 дней:

```cron
0 3 * * * cd /path/to/podbor && sqlite3 var/dialogs.sqlite ".backup backup/dialogs-$(date +\%F).sqlite" && find backup -name 'dialogs-*.sqlite' -mtime +14 -delete
```

Восстановление: остановить приложение, скопировать копию в `var/dialogs.sqlite`, запустить.

```bash
docker compose stop
cp backup/dialogs-YYYY-MM-DD.sqlite var/dialogs.sqlite
docker compose start
```

## 10. Режимы и переменные окружения (значения по умолчанию из кода)

Все переменные читает приложение при старте; после правки `.env` выполните `docker compose up -d`.

| Переменная | По умолчанию | Что задаёт | Где в коде |
|---|---|---|---|
| `REVIEW_MODE` | `off` | режим «ответ проверяет менеджер»: `off`, `selective`, `all`; переключается и на экране менеджера | `app/api/review.py` |
| `REVIEW_SLA_MIN` | 2 | сколько минут клиент видит «ответ проверяется» | `app/api/review.py` |
| `REVIEW_AUTO_SEND_MIN` | 0 | черновик старше N минут уходит клиенту с пометкой; 0 = никогда | `app/api/review.py` |
| `COPILOT_DRAFT` | `on` | черновик ответа менеджеру | `app/api/copilot.py` |
| `COPILOT_EAGER` | `0` | `1` = черновик сразу при передаче | `app/api/copilot.py` |
| `COPILOT_TIMEOUT_S` | 25 | срок черновика | `app/api/copilot.py` |
| `CLAIM_TTL_MIN` | 30 | через сколько минут без действий «взят в работу» сгорает | `app/api/manager.py` |
| `EVAL_CANDIDATES_DIR` | `var/eval_candidates` | куда экран менеджера кладёт случаи из «проблемных» диалогов | `app/api/mgr_tools.py` |
| `FEED_REFRESH_EVERY_H` | 0 | обновлять каталог каждые N часов внутри приложения; 0 = выключено (cron из раздела 4 работает отдельно) | `app/api/catalog_ops.py` |
| `FEED_URL` | `https://store.softline.ru/feeds/Mindbox.yml.gz` | адрес живого фида | `app/api/catalog_ops.py`, `app/catalog/refresh.py` |
| `FEED_MIN_OFFERS`, `FEED_MIN_PRICED` | 50000, 20000 | проверка нового каталога: меньше = обновление отклонено | `app/api/catalog_ops.py` |
| `FEED_TIMEOUT_S`, `FEED_REFRESH_TIMEOUT_S` | 300, 1800 | срок скачивания; срок всей команды обновления | `app/api/catalog_ops.py` |
| `DEMO_DIALOGS_PATH`, `DEMO_AUTOSEED`, `DEMO_RESEED_MIN` | `var/demo_dialogs.sqlite`, 1, 30 | база демонстрационных диалогов для `/manager.html?demo=1`; автозаполнение; пересев через N минут | `app/api/demo.py`, `python -m app.api.seed_demo` |
| `DAILY_BUDGET_RUB` | 0 | дневной предел расхода на модель в ₽ (день по Москве); 0 = выключено; сверх предела агент отвечает кодом | `app/api/budget.py` |
| `MAX_MESSAGE_CHARS`, `SPEC_MESSAGE_CHARS` | 2000, 12000 | предел сообщения; предел для вставленного списка спецификации | `app/agent/spec.py` |
| `DIALOG_RETENTION_DAYS` | 0 | срок хранения диалогов; 0 = не удалять | `app/api/purge.py` |

Архив старых диалогов (скрыть из очередей и статистики, ничего не удаляя): `python -m app.api.archive_dialogs --before 2026-11-27T12:00 --dry-run`, затем без `--dry-run`; `--list` и `--undo` описаны в начале файла `app/api/archive_dialogs.py`. Демо-диалоги: `python -m app.api.seed_demo`.
