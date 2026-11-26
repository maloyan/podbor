# Docs targets. Add to the main Makefile the line:  include tools/Makefile.inc
# USD_RUB = official ЦБ РФ rate for the date (https://www.cbr.ru/scripts/XML_daily.asp?date_req=26/11/2026).
# Russian cloud prices (per 1M tokens, without VAT 22 %), read 2026-11-26:
#   YandexGPT Pro 5.1 and Alice AI LLM Flash: https://aistudio.yandex.ru/docs/ru/ai-studio/pricing
#   GigaChat Lite: https://developers.sber.ru/docs/ru/gigachat/tariffs/legal-tariffs
# models.yaml presets yandexgpt-lite and gigachat-lite hold old estimates, so they are skipped here.
USD_RUB ?= 82.3130
COST_ARGS ?= --skip-preset yandexgpt-lite --skip-preset gigachat-lite \
	--extra-price "YandexGPT Pro 5.1=655.74:655.74:RUB" \
	--extra-price "Alice AI LLM Flash=81.97:163.93:RUB" \
	--extra-price "GigaChat Lite=53.28:53.28:RUB"
.PHONY: docs cost-sheet
cost-sheet:
	uv run python tools/cost_sheet.py --usd-rub $(USD_RUB) $(COST_ARGS)
docs: cost-sheet
	uv run python tools/update_readme.py --usd-rub $(USD_RUB) $(COST_ARGS)
