# Deploy «Подбор» with Docker Compose

One container runs the FastAPI app on port 8080. Compose binds it to `127.0.0.1:8791` on the host.
The catalog, the dialogs and the КП files live in `var/` on the host. The feed lives in `data/`.
Secrets live only in `.env`. The image does not hold `.env`, `var/`, `data/` or a `.venv`.

## 1. Run from zero

Copy the repository to the server. Then work in its folder.

```bash
cd /path/to/podbor
cp .env.example .env
chmod 600 .env
```

Edit `.env`. Set these values:

- `LLM_API_KEY`: the key of the model provider.
- `MANAGER_TOKEN`: a new random value. The manager screen asks for it.
- `RATE_LIMIT_PER_MIN`, `RATE_LIMIT_PER_DAY`: the limits per client IP. The public stand uses 20 and 400.

Make a random token:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(15))"
```

Put the data files in `data/`:

```bash
mkdir -p data var/logs var/kp
cp /path/to/feed.xml data/feed.xml            # YML feed, plain XML
cp /path/to/kp_template.pdf data/kp_template.pdf
```

Build the image and build the catalog inside the container (about 40 s, 350 MB of SQLite):

```bash
docker compose build
docker compose run --rm --no-deps app python -m app.catalog.ingest data/feed.xml var/catalog.sqlite
```

Start the stand and check it:

```bash
docker compose up -d
curl -s http://127.0.0.1:8791/healthz
```

The answer must show `"wiring":{"catalog":"real","kb":"real","kp":"real"}`.

Pages:

- `http://127.0.0.1:8791/`: the demo shop page with the chat widget.
- `http://127.0.0.1:8791/manager.html`: the manager screen. It asks for `MANAGER_TOKEN`.

Another host port: set `HOST_PORT` in the shell or in a `.env` file next to `docker-compose.yml` before `docker compose up`.
The container user has UID 1000. If the owner of `var/` on the host has another UID, build with `UID=$(id -u) GID=$(id -g) docker compose build`.

## 2. Daily feed refresh

The live feed is `https://store.softline.ru/feeds/Mindbox.yml.gz` (the organizer named this URL in the task chat on 2026-11-26; it is the default of `app/catalog/refresh.py`). The older `https://store.softline.ru/feeds/Softline.yml.gz` also answers; pass it with `--url` if the default fails. The feed is the full catalog. The shop updates it several times a day. One refresh a day is enough.

The command does these steps:

1. It downloads the feed to a temp file (browser User-Agent, timeout, size limit).
2. It unpacks the file if the bytes are gzip. A plain XML file also works.
3. It builds a new catalog in a temp file.
4. It checks the new catalog: the schema, more than 50,000 offers, at least 20,000 priced offers, and an offer count within ±30 % of the current catalog.
5. It keeps the current file as `var/catalog.prev.sqlite` and renames the new file onto `var/catalog.sqlite`.
6. It writes one JSON line to `var/logs/refresh.log`: counts, the feed date, the time, the error if any.

If a check fails, the current catalog stays and the exit code is 1.
The running app checks the catalog file once a minute. It opens the new file by itself. No restart is necessary.
The category list in the system prompt stays from the start of the process. Restart the container after a large change of categories.

Run it by hand:

```bash
docker compose exec -T app python -m app.catalog.refresh
tail -1 var/logs/refresh.log
```

Run it every day at 04:30 with cron (`crontab -e`):

```cron
30 4 * * * cd /path/to/podbor && docker compose exec -T app python -m app.catalog.refresh >> var/logs/refresh.cron.log 2>&1
```

Roll back to the previous catalog:

```bash
cp var/catalog.prev.sqlite var/catalog.sqlite.tmp && mv var/catalog.sqlite.tmp var/catalog.sqlite
```

Without Docker: `make refresh`.

Note: the hackathon stand runs on the task feed of 2026-11-25, so the jury sees the task data. Do not add the cron line there before the results.

## 3. Stand layout

```
podbor/
  .env                  secrets and limits, mode 600, not in git, not in the image
  docker-compose.yml    one service "app", restart unless-stopped, 127.0.0.1:8791 -> 8080
  Dockerfile            python:3.12-slim + uv, non-root user "app", healthcheck on /healthz
  data/                 feed.xml, kp_template.pdf (bind mount, read by the ingest)
  var/                  bind mount, written by the app
    catalog.sqlite      catalog (ingest or refresh)
    catalog.prev.sqlite previous catalog after a refresh
    dialogs.sqlite      dialogs, steps, manager queue, knowledge base answers
    kp/                 КП PDF files
    logs/               steps.jsonl, refresh.log
```

A public address needs a reverse proxy or a tunnel in front of `127.0.0.1:8791`. The app reads the client IP from `X-Forwarded-For` for the rate limit.

Useful commands:

```bash
docker compose ps
docker compose logs -f --tail 100 app
docker stats --no-stream podbor-app-1
docker compose restart
```

## 4. Backup of the dialogs

`var/dialogs.sqlite` holds all dialogs and manager answers. Use the SQLite backup command. It gives a consistent copy while the app runs.

```bash
mkdir -p backup
sqlite3 var/dialogs.sqlite ".backup backup/dialogs-$(date +%F).sqlite"
```

If the host has no `sqlite3`, use the container:

```bash
docker compose exec -T app python -c "import sqlite3; s=sqlite3.connect('var/dialogs.sqlite'); d=sqlite3.connect('var/dialogs.backup.sqlite'); s.backup(d)"
mv var/dialogs.backup.sqlite backup/dialogs-$(date +%F).sqlite
```

Daily backup with cron, keep 14 days:

```cron
0 3 * * * cd /path/to/podbor && sqlite3 var/dialogs.sqlite ".backup backup/dialogs-$(date +\%F).sqlite" && find backup -name 'dialogs-*.sqlite' -mtime +14 -delete
```

Restore: stop the app, copy the backup onto `var/dialogs.sqlite`, start the app.

```bash
docker compose stop
cp backup/dialogs-YYYY-MM-DD.sqlite var/dialogs.sqlite
docker compose start
```

## 5. Switch the model

The app talks to any OpenAI-compatible endpoint. Three variables in `.env` select it:

- `LLM_BASE_URL`: the endpoint, for example `https://openrouter.ai/api/v1`.
- `LLM_API_KEY`: the key for this endpoint.
- `LLM_MODEL`: the model name at this endpoint.
- `LLM_TIMEOUT`: seconds per model call.

`LLM_PROVIDER` picks the client: empty = the OpenAI-compatible client above; `gigachat` = GigaChat (cloud in Russia, key `GIGACHAT_AUTH_KEY`); `llamacpp` = an own llama.cpp server in the customer's contour. The exact variables for each are in `docs/MODEL_CHOICE.md`, section «Как переключить»; the measured quality of each is in its top table.

`app/agent/models.yaml` holds the presets: endpoint, model name, prices per 1M tokens, and whether the preset passed the scripted check. The cost numbers in the answers use the prices of the preset. Add a preset there when you add a model. `docs/MODEL_CHOICE.md` explains the default.

Steps:

```bash
nano .env                       # change LLM_BASE_URL, LLM_API_KEY, LLM_MODEL
docker compose up -d            # recreates the container with the new env
curl -s http://127.0.0.1:8791/healthz   # "model" shows the new name
```

A change of `models.yaml` is a code change. Rebuild after it:

```bash
docker compose up -d --build
```
