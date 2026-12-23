"""Readiness is a dependency/schema check, not a static successful HTTP response."""

from hashlib import sha256
from types import SimpleNamespace

import psycopg
import pytest
from fastapi.testclient import TestClient
from pts_platform import runtime
from pts_platform.runtime import RuntimeSettings
from test_runtime_config import env


class PG:
    def __init__(self, heads=None, error=None):
        self.heads = runtime.expected_postgres_heads() if heads is None else heads
        self.error = error
        self.queries = []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def execute(self, query):
        self.queries.append(query)
        if self.error:
            raise self.error
        return self

    def fetchall(self):
        return [(head,) for head in self.heads]


def test_postgres_probes_tables_and_bounds_connections_without_discarding_search_path(monkeypatch):
    settings = RuntimeSettings.from_environment(
        env(
            PTS_POSTGRES_DSN=(
                "dbname=pts options='-c search_path=isolated' password=private-password"
            )
        )
    )
    pg = PG()
    calls = []
    monkeypatch.setattr(runtime.psycopg, "connect", lambda **kw: (calls.append(kw), pg)[1])
    assert runtime.check_postgres(settings) == "ok"
    assert len(pg.queries) >= 5
    assert calls[0]["connect_timeout"] == settings.timeout_seconds
    assert "search_path=isolated" in calls[0]["options"]
    assert "statement_timeout=" in calls[0]["options"]


@pytest.mark.parametrize("heads", [[], ["old"], ["0016_serial_step_identities", "unknown"]])
def test_postgres_rejects_missing_old_or_extra_migration_heads(monkeypatch, heads):
    monkeypatch.setattr(runtime.psycopg, "connect", lambda **kw: PG(heads))
    assert runtime.check_postgres(RuntimeSettings.from_environment(env())) == "schema_mismatch"


@pytest.mark.parametrize(
    "error,expected",
    [
        (psycopg.errors.UndefinedTable("private-password"), "schema_mismatch"),
        (psycopg.errors.UndefinedColumn("private-password"), "schema_mismatch"),
        (psycopg.OperationalError("private-password"), "unavailable"),
    ],
)
def test_postgres_error_categories_never_return_driver_message(monkeypatch, error, expected):
    monkeypatch.setattr(runtime.psycopg, "connect", lambda **kw: PG(error=error))
    assert runtime.check_postgres(RuntimeSettings.from_environment(env())) == expected


class CH:
    def __init__(self, columns=None, error=None):
        self.columns = runtime.CLICKHOUSE_COLUMNS if columns is None else columns
        self.error = error
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.closed = True

    def query(self, query):
        if self.error:
            raise self.error
        rows = [("MergeTree",)] if "system.tables" in query else list(self.columns.items())
        return SimpleNamespace(result_rows=rows)


@pytest.mark.parametrize("columns", [None, {}, {"payload": "UInt64"}])
def test_clickhouse_checks_actual_column_contract_and_closes_client(monkeypatch, columns):
    client = CH(columns)
    calls = []
    monkeypatch.setattr(
        runtime.clickhouse_connect, "get_client", lambda **kw: (calls.append(kw), client)[1]
    )
    result = runtime.check_clickhouse(RuntimeSettings.from_environment(env()))
    assert result == ("ok" if columns is None else "schema_mismatch")
    assert client.closed
    assert calls[0]["connect_timeout"] == calls[0]["send_receive_timeout"] == 3
    assert calls[0]["autogenerate_session_id"] is False


def test_clickhouse_fault_closes_client_and_hides_exception(monkeypatch):
    client = CH(error=RuntimeError("private-password"))
    monkeypatch.setattr(runtime.clickhouse_connect, "get_client", lambda **kw: client)
    assert runtime.check_clickhouse(RuntimeSettings.from_environment(env())) == "unavailable"
    assert client.closed


def application(monkeypatch, tmp_path):
    source = env()
    catalog = tmp_path / "writers.json"
    catalog.write_text(
        '[{"token_sha256":"' + sha256(b"x" * 43).hexdigest() + '","projects":["p"]}]'
    )
    source["PTS_PROJECT_WRITERS_FILE"] = str(catalog)
    return runtime.app_from_environment(source)


def test_factory_is_lazy_and_readiness_degrades_and_recovers_without_losing_auth(
    monkeypatch, tmp_path
):
    checks = {"postgres": "ok", "clickhouse": "ok"}
    calls = []
    monkeypatch.setattr(
        runtime, "check_dependencies", lambda settings: (calls.append(True), checks.copy())[1]
    )
    app = application(monkeypatch, tmp_path)
    assert not calls
    with TestClient(app) as client:
        assert calls
        assert (
            client.get("/health/live").status_code == client.get("/health/ready").status_code == 200
        )
        assert client.get("/api/v1/projects/p/audit-logs").status_code == 401
        checks["postgres"] = "unavailable"
        assert client.get("/health/ready").status_code == 503
        assert client.get("/health/live").status_code == 200
        checks["postgres"] = "ok"
        assert client.get("/health/ready").status_code == 200
    assert not app.state.started


def test_startup_failure_is_not_an_operational_server(monkeypatch, tmp_path):
    monkeypatch.setattr(
        runtime,
        "check_dependencies",
        lambda settings: {"postgres": "ok", "clickhouse": "unavailable"},
    )
    with pytest.raises(runtime.RuntimeDependencyError, match="DEPENDENCIES_NOT_READY"):
        with TestClient(application(monkeypatch, tmp_path)):
            pytest.fail("Application must refuse startup")
