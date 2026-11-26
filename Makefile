.PHONY: setup ingest refresh test run eval
setup:
	uv sync
ingest:
	uv run python -m app.catalog.ingest data/feed.xml var/catalog.sqlite
# Daily live feed refresh (atomic swap; the app reopens the file within a minute). Cron example:
# 30 4 * * * cd /path/to/podbor && docker compose exec -T app python -m app.catalog.refresh >> var/logs/refresh.cron.log 2>&1
refresh:
	uv run python -m app.catalog.refresh --out var/catalog.sqlite
test:
	uv run pytest
run:
	uv run uvicorn app.api.main:app --host 0.0.0.0 --port 8080
eval:
	uv run python -m eval.run

include tools/Makefile.inc
