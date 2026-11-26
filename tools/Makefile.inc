# Docs targets. The main Makefile has the line:  include tools/Makefile.inc
# USD_RUB = official ЦБ РФ rate for the date (https://www.cbr.ru/scripts/XML_daily.asp?date_req=26/11/2026).
# Russian cloud prices (per 1M tokens, without VAT 22 %), read 2026-11-26:
#   YandexGPT Pro 5.1 and Alice AI LLM Flash: https://aistudio.yandex.ru/docs/ru/ai-studio/pricing
#   GigaChat Lite: https://developers.sber.ru/docs/ru/gigachat/tariffs/legal-tariffs
# models.yaml presets yandexgpt-lite and gigachat-lite hold old estimates, so they are skipped here.
#
# make docs                       all numbers from eval/last_run.json (refused if it has fewer than 60 dialogs)
# make docs RUN=eval/runs/x.json  from another full run
# make docs ALLOW_SMALL=1         build from a partial run on purpose (never for the submit)
USD_RUB ?= 82.3130
RUN ?= eval/last_run.json
RUN_ARGS = --run $(RUN) $(if $(ALLOW_SMALL),--allow-small,)
COST_ARGS ?= --skip-preset yandexgpt-lite --skip-preset gigachat-lite \
	--extra-price "YandexGPT Pro 5.1=655.74:655.74:RUB" \
	--extra-price "Alice AI LLM Flash=81.97:163.93:RUB" \
	--extra-price "GigaChat Lite=53.28:53.28:RUB"
.PHONY: docs cost-sheet check-docs
cost-sheet:
	uv run python tools/cost_sheet.py --usd-rub $(USD_RUB) $(RUN_ARGS) $(COST_ARGS)
check-docs:
	uv run python tools/check_docs.py --markers
docs: cost-sheet
	uv run python tools/update_readme.py --usd-rub $(USD_RUB) $(RUN_ARGS) $(COST_ARGS)
	uv run python tools/check_docs.py --markers
