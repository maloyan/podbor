.PHONY: setup ingest test run eval
setup:
	uv sync
ingest:
	uv run python -m app.catalog.ingest data/feed.xml var/catalog.sqlite
test:
	uv run pytest
run:
	uv run uvicorn app.api.main:app --host 0.0.0.0 --port 8080
eval:
	uv run python -m eval.run
