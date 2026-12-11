SHELL := /bin/bash
export UV_CACHE_DIR ?= $(CURDIR)/.local/uv-cache
.PHONY: bootstrap test lint check

bootstrap:
	uv sync --locked

test:
	uv run --locked pytest

lint:
	uv run --locked ruff check .
	uv run --locked ruff format --check .

check: lint test
