# Docs targets. The main Makefile has the line:  include tools/Makefile.inc
# USD_RUB = official ЦБ РФ rate for the date (https://www.cbr.ru/scripts/XML_daily.asp?date_req=26/11/2026).
# Russian cloud prices (per 1M tokens, without VAT 22 %), read 2026-11-26:
#   YandexGPT Pro 5.1 and Alice AI LLM Flash: https://aistudio.yandex.ru/docs/ru/ai-studio/pricing
#   GigaChat Lite: https://developers.sber.ru/docs/ru/gigachat/tariffs/legal-tariffs
# models.yaml presets yandexgpt-lite and gigachat-lite hold old estimates, so they are skipped here.
#
# SOURCE RUN of every number of the default model: ONE variable. Switch to a newer official run in 3 steps:
#   1. set SOURCE_RUN to the stem of its JSONL (eval/runs/<SOURCE_RUN>.jsonl), and SOURCE_META to the
#      eval/last_run.json-style file that eval/run.py wrote for it (date, commit, model);
#   2. make summaries     (writes eval/summaries/<SOURCE_RUN>.json; needs eval/runs/, not in git)
#   3. make docs && make check-docs
# Or once, with no edit:  make summaries docs SOURCE_RUN=wave9_all_2026-11-27 SOURCE_META=eval/last_run.json
# The documents read eval/summaries/<SOURCE_RUN>.json, not eval/last_run.json: each eval run overwrites
# eval/last_run.json, so a new run never changes the documents by itself.
#
# make docs                       all numbers from the source run (refused if it has fewer than 60 dialogs)
# make docs RUN=eval/runs/x.json  from another full run (a last_run.json-style file or a summary)
# make docs ALLOW_SMALL=1         build from a partial run on purpose (never for the submit)
# make summaries                  rebuild eval/summaries/*.json from the run JSONL (needs eval/runs/, not in git)
USD_RUB ?= 82.3130
# FINAL runs of 28.11 (started 02:58 MSK; the file names keep 2026-11-27): the stand's model (qwen/qwen3.8-27b) on the
# final code, commit FINAL_COMMIT,
# frozen copy of the code, rule-based simulated client, concurrency 3, the STAND SETTING: REASONING_DEFAULT=off and
# REASONING_FAST=off (the defaults of docker-compose.yml and .env.example), so no model call runs with hidden
# reasoning. The code default of the loop stays low (app/agent/loop.py). The summaries record REASONING_DEFAULT=off.
# The earlier final runs on commit 8ec8dde with REASONING_DEFAULT=low are kept only as eval/runs/prev8ec8dde_low_*
# (not in git, not read by the documents). The runs on commit 6009edc with REASONING_DEFAULT=off are kept only as
# eval/runs/prev6009edc_off_* (not in git, not read by the documents). The reports print «Commit: none», so the commit
# comes from FINAL_COMMIT. Run-to-run spread on the same code: docs/data/runs_2026-11-28/ (paired passes 4dabbc3 / 6009edc).
# Suites: all (SOURCE_RUN), attacks (ATTACKS_RUN), mix = jury12 + spec + customer in one run (SUITE_JURY12, SUITE_SPEC).
FINAL_COMMIT ?= 4dabbc3
SOURCE_RUN ?= final_qwen38_27b_all_2026-11-27
SOURCE_META ?= eval/runs/report_final_qwen38_27b_all.md
ATTACKS_RUN ?= final_qwen38_27b_attacks_2026-11-27
# Open-weights runs of 27.11 (organizer's rule, task chat message 115: the stand model must have open weights).
# They compare MODELS on one code (table OPEN_TABLE of docs/MODEL_CHOICE.md) and are not rerun on FINAL_COMMIT.
# Code of commit 39855fc (its reports print «Commit: none»), rule-based simulated client, concurrency 3. Reasoning:
# the loop of 39855fc passes REASONING_DEFAULT=low per call, so the open models ran with short hidden reasoning;
# LLM_REASONING=off in the environment had no effect. The summaries record REASONING_DEFAULT=low. One JSONL per model and suite: eval/runs/open_<tag>_<suite>_2026-11-27.jsonl,
# suites all, attacks, mix (mix = jury12 + spec + customer in one run). haiku_ref = the closed reference model.
OPEN_COMMIT ?= 39855fc
OPEN_TAGS = qwen38_27b ds41flash gemma4_31b haiku_ref
OPEN_SUITES = all attacks mix
OPEN_SET = --setting simulated_client=rules --setting concurrency=3
# Runs of the other suites, one stem each (table «Наборы проверок» of README.md reads them). Each stem has
# eval/runs/<stem>.jsonl and eval/runs/report_<report name>.md. An empty value = no run of that suite.
# The w12 runs ran on the working tree that became commit ca305af (their reports print the parent, fb4fa44).
# jury12 and spec: the final mix run (commit FINAL_COMMIT, REASONING_DEFAULT=off). jury, jury10, jury11 and replay:
# runs of 27.11 on the stand's model (Qwen3.8-27B) with REASONING_DEFAULT=low, NOT rerun on FINAL_COMMIT. Their reports print commit 07c3548: it is 750c65a plus one
# fix in eval/replay.py (the eval tool), so the agent code (app/, web/) is that of 750c65a. Same settings as the open
# runs (OPEN_SET, REASONING_DEFAULT=low per call). summaries reads the commit from the report.
W12_COMMIT ?= ca305af
SUITE_JURY ?=open_qwen38_27b_jury_2026-11-27
SUITE_JURY10 ?= open_qwen38_27b_jury10_2026-11-27
SUITE_JURY11 ?= open_qwen38_27b_jury11_2026-11-27
SUITE_JURY12 ?= final_qwen38_27b_mix_2026-11-27
SUITE_SPEC ?= final_qwen38_27b_mix_2026-11-27
SUITE_REPLAY ?= open_qwen38_27b_replay_2026-11-27
# GigaChat-2-Max on the code of commit a712f8f: one JSONL per suite, summary = eval/summaries/giga_w11_<suite>.json
GIGA_COMMIT ?= a712f8f
# Commit of the code that runs on the stand (GET /version of the stand). The ONE place for it: the documents name
# the stand's commit only through this variable (tools/update_readme.py). The code of the stand (app/, web/,
# docker-compose.yml) = commit 4dabbc3 = FINAL_COMMIT; later commits change documents only.
# tools/update_readme.py checks with git, per run commit, whether app/ and web/ equal those of SHIPPED_COMMIT.
SHIPPED_COMMIT ?= 4dabbc3
GIGA_SUITES ?= all jury jury10 jury11 spec attacks
RUN ?= eval/summaries/$(SOURCE_RUN).json
RUN_ARGS = --run $(RUN) $(if $(ALLOW_SMALL),--allow-small,)
COST_ARGS ?= --skip-preset yandexgpt-lite --skip-preset gigachat-lite \
	--extra-price "YandexGPT Pro 5.1=655.74:655.74:RUB" \
	--extra-price "Alice AI LLM Flash=81.97:163.93:RUB" \
	--extra-price "GigaChat Lite=53.28:53.28:RUB"
.PHONY: docs cost-sheet check-docs summaries replay-doc
cost-sheet:
	uv run python tools/cost_sheet.py --usd-rub $(USD_RUB) $(RUN_ARGS) $(COST_ARGS)
check-docs:
	uv run python tools/check_docs.py --markers
	uv run python tools/update_readme.py --check --usd-rub $(USD_RUB) $(RUN_ARGS) $(COST_ARGS)
docs: cost-sheet
	uv run python tools/update_readme.py --usd-rub $(USD_RUB) $(RUN_ARGS) $(COST_ARGS)
	uv run python tools/check_docs.py --markers
# Model comparison on one code version (commit 247b2dc, suite all, rule-based simulated client, concurrency 3).
# Pass 1: default settings of app/agent/loop.py (LLM_CALL_TIMEOUT_S 10, TURN_DEADLINE_S 16, reasoning by provider).
# Pass 2 (_noreason): LLM_REASONING=off, LLM_CALL_TIMEOUT_S=40, TURN_DEADLINE_S=80.
BENCH_COMMIT = 247b2dc
BENCH_TAGS = haiku ds41flash ds4flash gemma4_31b gemma4_26b_a4b qwen38_27b qwen36_35b_a3b mistral_small glm53flash \
	lfm25_24b_a2b nemotron3_nano granite42_8b
BENCH_NOREASON = qwen38_27b ds41flash gemma4_26b_a4b qwen36_35b_a3b nemotron3_nano
BENCH_SET1 = --setting simulated_client=rules --setting concurrency=3 --setting LLM_CALL_TIMEOUT_S=10 \
	--setting TURN_DEADLINE_S=16 --setting LLM_REASONING=default
BENCH_SET2 = --setting simulated_client=rules --setting concurrency=3 --setting LLM_CALL_TIMEOUT_S=40 \
	--setting TURN_DEADLINE_S=80 --setting LLM_REASONING=off
summaries:
	for t in $(OPEN_TAGS); do r=""; case $$t in haiku_ref) ;; *) r="--setting REASONING_DEFAULT=low";; esac; \
		for s in $(OPEN_SUITES); do uv run python tools/summarize_run.py eval/runs/open_$${t}_$${s}_2026-11-27.jsonl \
		--report eval/runs/report_open_$${t}_$$s.md --commit $(OPEN_COMMIT) $(OPEN_SET) $$r --eval-usd-rub $(USD_RUB) \
		--out eval/summaries/open_$${t}_$${s}_2026-11-27.json || exit 1; done; done
	for s in all attacks mix; do uv run python tools/summarize_run.py eval/runs/final_qwen38_27b_$${s}_2026-11-27.jsonl \
		--report eval/runs/report_final_qwen38_27b_$$s.md --commit $(FINAL_COMMIT) $(OPEN_SET) \
		--setting REASONING_DEFAULT=off --setting REASONING_FAST=off --eval-usd-rub $(USD_RUB) \
		--out eval/summaries/final_qwen38_27b_$${s}_2026-11-27.json || exit 1; done
	uv run python -m eval.attacks_summary --jsonl eval/runs/$(ATTACKS_RUN).jsonl --commit $(FINAL_COMMIT)
	uv run python tools/summarize_run.py eval/runs/w12_all_2026-11-27.jsonl --report eval/runs/report_w12_all.md \
		--commit $(W12_COMMIT) --eval-usd-rub $(USD_RUB) --out eval/summaries/w12_all_2026-11-27.json
	uv run python tools/summarize_run.py eval/runs/w12_jury12_2026-11-27.jsonl --report eval/runs/report_w12_jury12.md \
		--commit $(W12_COMMIT) --eval-usd-rub $(USD_RUB) --out eval/summaries/w12_jury12_2026-11-27.json
	uv run python tools/summarize_run.py eval/runs/wave11_all_2026-11-27.jsonl --summary eval/last_run.json \
		--eval-usd-rub $(USD_RUB) --out eval/summaries/wave11_all_2026-11-27.json
	for s in $(SUITE_JURY) $(SUITE_JURY10) $(SUITE_JURY11) $(SUITE_JURY12) $(SUITE_SPEC) $(SUITE_REPLAY); do \
		c=""; case $$s in open_*_mix_*|final_*) continue;; open_*) c="$(OPEN_SET) --setting REASONING_DEFAULT=low";; w12_*) c="--commit $(W12_COMMIT)";; esac; \
		uv run python tools/summarize_run.py eval/runs/$$s.jsonl --report eval/runs/report_$${s%_2026-11-27}.md $$c \
		--eval-usd-rub $(USD_RUB) --out eval/summaries/$$s.json || exit 1; done
	for t in $(GIGA_SUITES); do uv run python tools/summarize_run.py eval/runs/giga_w11_$${t}_2026-11-27.jsonl \
		--report eval/runs/report_giga_w11_$$t.md --provider gigachat --commit $(GIGA_COMMIT) \
		--eval-usd-rub $(USD_RUB) --out eval/summaries/giga_w11_$${t}_2026-11-27.json || exit 1; done
	uv run python tools/summarize_run.py eval/runs/wave8_jury_haiku_2026-11-27.jsonl --keep-meta \
		--report eval/runs/report_jury_haiku_w8.md --eval-usd-rub $(USD_RUB) \
		--out eval/summaries/wave8_jury_haiku_2026-11-27.json
	uv run python tools/summarize_run.py eval/runs/wave7_gigachat_2026-11-27.jsonl --report eval/runs/report_w7_gigachat.md \
		--provider gigachat --commit $(BENCH_COMMIT) $(BENCH_SET1) --eval-usd-rub $(USD_RUB) \
		--out eval/summaries/wave7_gigachat_2026-11-27.json
	for t in $(BENCH_TAGS); do uv run python tools/summarize_run.py eval/runs/bench_w7_$$t.jsonl \
		--report eval/runs/report_bench_$$t.md --commit $(BENCH_COMMIT) $(BENCH_SET1) --eval-usd-rub $(USD_RUB) \
		--out eval/summaries/bench_w7_$$t.json || exit 1; done
	for t in $(BENCH_NOREASON); do uv run python tools/summarize_run.py eval/runs/bench_w7_$${t}_noreason.jsonl \
		--report eval/runs/report_bench_$${t}_noreason.md --commit $(BENCH_COMMIT) $(BENCH_SET2) \
		--eval-usd-rub $(USD_RUB) --out eval/summaries/bench_w7_$${t}_noreason.json || exit 1; done
	uv run python tools/summarize_run.py eval/runs/gigachat_2026-11-26_v2.jsonl --keep-split --report eval/report_gigachat.md \
		--provider gigachat --eval-usd-rub $(USD_RUB) --out eval/summaries/gigachat_2026-11-26_v2.json
	uv run python tools/summarize_run.py eval/runs/selfhosted_2026-11-26.jsonl --keep-split --report eval/report_selfhosted.md \
		--provider llamacpp --commit 79b612b --eval-usd-rub $(USD_RUB) --out eval/summaries/selfhosted_2026-11-26.json
# Replay of the 495 real requests (eval/replay.py, docs/REPLAY.md): number blocks of docs/REPLAY.md from
# eval/replay_summary.json. The summary comes from: uv run python -m eval.replay --summarize <run.jsonl>
replay-doc:
	uv run python tools/replay_doc.py
