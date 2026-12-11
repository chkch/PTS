SHELL := /bin/bash
export UV_CACHE_DIR ?= $(CURDIR)/.local/uv-cache
GO_BIN ?= go
.PHONY: bootstrap test lint check mock-test mock-build smoke-tools engine-smoke engine-snapshot-smoke native-test

bootstrap:
	uv sync --locked

test:
	uv run --locked pytest

lint:
	uv run --locked ruff check .
	uv run --locked ruff format --check .

check: lint test

mock-test:
	cd poc/mock-services/http && $(GO_BIN) test -race ./...

native-test:
	cd poc/native-executor && $(GO_BIN) test -race ./...

mock-build:
	mkdir -p .local/bin
	cd poc/mock-services/http && $(GO_BIN) build -trimpath -o $(CURDIR)/.local/bin/mock-http ./cmd/mock-http

smoke-tools:
	uv sync --locked --group engines
	uv run --locked python scripts/install-smoke-tools.py

engine-smoke: mock-build
	uv run --locked --group engines python scripts/engine-smoke.py

engine-snapshot-smoke: mock-build
	uv run --locked --group engines python scripts/engine-snapshot-smoke.py
