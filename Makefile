SYSTEM ?= null
LOCAL_DB = postgresql://casefile:casefile@localhost:5433/casefile

.PHONY: help install test test-db live lint fmt schemas eval db db-down runs restore jaeger traces chart ui

help:
	@echo "make install   create the venv and install everything (uv sync)"
	@echo "make test      run the test suite (no API keys, no services needed)"
	@echo "make db        start Postgres in Docker (port 5433); make db-down stops it"
	@echo "make test-db   the full suite, store tests included, against that Postgres"
	@echo "make runs      list stored runs; replay with: uv run python -m casefile.runs replay <run>"
	@echo "make restore   rebuild an eval's runs from the committed recordings: make restore RESULTS=..."
	@echo "make ui        the review UI at http://127.0.0.1:8000 (RESULTS=... for one eval's runs)"
	@echo "make chart     redraw docs/images/cost-per-claim.png from the final results"
	@echo "make jaeger    start the Jaeger trace viewer (http://localhost:16686)"
	@echo "make traces    check every run in a results file against its trace: make traces RESULTS=..."
	@echo "make live      check the real Gemini API (needs GEMINI_API_KEY in .env)"
	@echo "make lint      ruff lint + format check, same as CI"
	@echo "make fmt       auto-format and auto-fix"
	@echo "make schemas   regenerate schemas/*.schema.json from the contracts"
	@echo "make eval      grade a system on every case: make eval SYSTEM=null"

install:
	uv sync

test:
	uv run pytest -q

test-db:
	CASEFILE_DATABASE_URL=$(LOCAL_DB) uv run pytest -q -rs

live:
	uv run pytest -q -m live -rs

lint:
	uv run ruff check .
	uv run ruff format --check .

fmt:
	uv run ruff format .
	uv run ruff check --fix .

schemas:
	uv run python -m casefile.contracts.export

eval:
	uv run python -m casefile.eval.run --system $(SYSTEM) $(if $(MAX_USD),--max-usd $(MAX_USD))

db:
	docker compose up -d --wait

db-down:
	docker compose --profile tracing down

jaeger:
	docker compose --profile tracing up -d --wait jaeger

traces:
	uv run python -m casefile.tracing $(RESULTS)

runs:
	uv run python -m casefile.runs list

restore:
	uv run python -m casefile.runs restore $(RESULTS)

ui:
	uv run python -m casefile.ui $(if $(RESULTS),--results $(RESULTS))

chart:
	uv run python -m casefile.eval.chart results/2026-12-21-gemini-reviewer-reasons-medium-2.json results/2026-12-21-gemini-reviewer-reasons-medium-ceiling-0.003-2.json docs/images/cost-per-claim.png
