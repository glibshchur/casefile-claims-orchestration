SYSTEM ?= null

.PHONY: help install test lint fmt schemas eval

help:
	@echo "make install   create the venv and install everything (uv sync)"
	@echo "make test      run the test suite (no API keys, no services needed)"
	@echo "make lint      ruff lint + format check, same as CI"
	@echo "make fmt       auto-format and auto-fix"
	@echo "make schemas   regenerate schemas/*.schema.json from the contracts"
	@echo "make eval      grade a system on every case: make eval SYSTEM=null"

install:
	uv sync

test:
	uv run pytest -q

lint:
	uv run ruff check .
	uv run ruff format --check .

fmt:
	uv run ruff format .
	uv run ruff check --fix .

schemas:
	uv run python -m casefile.contracts.export

eval:
	uv run python -m casefile.eval.run --system $(SYSTEM)
