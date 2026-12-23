SHELL := /bin/bash
export UV_CACHE_DIR ?= $(CURDIR)/.local/uv-cache
GO_BIN ?= go
.PHONY: bootstrap dev health db-migrate test test-task test-batch lint check mock-test mock-build smoke-tools engine-smoke engine-snapshot-smoke engine-load-p07 engine-ws-p10 engine-ws-density native-test runner-build

bootstrap:
	uv sync --locked

dev:
	uv run --locked pts-platform serve

health:
	uv run --locked pts-platform check

db-migrate:
	uv run --locked pts-platform migrate

test:
	uv run --locked pytest

# Per-task selectors are explicit; larger related suites run once per completed batch.
test-task:
	@test -n "$(TESTS)" || { echo 'Set TESTS to the affected pytest paths/selectors'; exit 2; }
	uv run --locked pytest -q $(TESTS)

test-batch:
	@test -n "$(TESTS)" || { echo 'Set TESTS to the related batch suites'; exit 2; }
	uv run --locked pytest -q $(TESTS)

engine-ws-density: mock-build
	uv run --locked --group engines python scripts/engine-ws-density.py $(DENSITY_ARGS)

lint:
	uv run --locked ruff check .
	uv run --locked ruff format --check .

check: lint test

mock-test:
	cd poc/mock-services/http && $(GO_BIN) test -race ./...
	cd poc/mock-services/ws && $(GO_BIN) test -race ./...

native-test:
	cd runner && $(GO_BIN) test -race ./...

runner-build:
	mkdir -p .local/bin
	cd runner && $(GO_BIN) build -trimpath -o $(CURDIR)/.local/bin/ ./cmd/pts-runner ./cmd/lease-supervisor ./cmd/runner-issue

mock-build:
	mkdir -p .local/bin
	cd poc/mock-services/http && $(GO_BIN) build -trimpath -o $(CURDIR)/.local/bin/mock-http ./cmd/mock-http
	cd poc/mock-services/ws && $(GO_BIN) build -trimpath -o $(CURDIR)/.local/bin/mock-ws ./cmd/mock-ws

smoke-tools:
	uv sync --locked --group engines
	uv run --locked python scripts/install-smoke-tools.py

engine-smoke: mock-build
	uv run --locked --group engines python scripts/engine-smoke.py

engine-snapshot-smoke: mock-build
	uv run --locked --group engines python scripts/engine-snapshot-smoke.py

engine-load-p07: mock-build
	uv run --locked --group engines python scripts/engine-load-p07.py

engine-ws-p10: mock-build
	uv run --locked --group engines python scripts/engine-ws-p10.py
