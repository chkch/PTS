"""Actual PG/CH schema, authorization and lifecycle checks for the installed runtime."""

import json
import os
from hashlib import sha256
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

import clickhouse_connect
import psycopg
import pytest
from alembic import command
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import make_conninfo
from pts_platform import runtime
from pts_platform.ingest import TelemetryIngest

pytestmark = pytest.mark.skipif(
    not (os.getenv("PTS_TEST_POSTGRES_DSN") and os.getenv("PTS_TEST_CLICKHOUSE_DSN")),
    reason="Set both PTS_TEST_POSTGRES_DSN and PTS_TEST_CLICKHOUSE_DSN for real runtime checks",
)


@pytest.fixture
def deployment(tmp_path):
    pg_dsn = os.environ["PTS_TEST_POSTGRES_DSN"]
    ch_dsn = os.environ["PTS_TEST_CLICKHOUSE_DSN"]
    name = "runtime_" + uuid4().hex
    catalog = tmp_path / "writers.json"
    token = "r" * 43
    catalog.write_text(
        json.dumps([{"token_sha256": sha256(token.encode()).hexdigest(), "projects": ["p"]}])
    )
    with (
        psycopg.connect(pg_dsn, autocommit=True) as pg,
        clickhouse_connect.get_client(dsn=ch_dsn, autogenerate_session_id=False) as admin,
    ):
        pg.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(name)))
        try:
            admin.command(f"CREATE DATABASE {name}")
            url = urlsplit(ch_dsn)
            source = {
                "PTS_POSTGRES_DSN": make_conninfo(pg_dsn, options=f"-c search_path={name}"),
                "PTS_CLICKHOUSE_DSN": urlunsplit(url._replace(path="/" + name)),
                "PTS_PROJECT_WRITERS_FILE": str(catalog),
            }
            yield source, token
        finally:
            admin.command(f"DROP DATABASE IF EXISTS {name} SYNC")
            pg.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(name)))


def initialize(source):
    settings = runtime.RuntimeSettings.from_environment(source)
    command.upgrade(runtime.migration_config(settings), "head")
    with runtime.clickhouse_client(settings) as client:
        TelemetryIngest(client).initialize()
    return settings


def test_empty_databases_refuse_startup_then_explicit_migration_is_idempotent(deployment):
    source, _ = deployment
    settings = runtime.RuntimeSettings.from_environment(source)
    assert runtime.check_dependencies(settings) == {
        "postgres": "schema_mismatch",
        "clickhouse": "schema_mismatch",
    }
    with pytest.raises(runtime.RuntimeDependencyError):
        with TestClient(runtime.app_from_environment(source)):
            pytest.fail("Fresh schemas must not start as ready")
    initialize(source)
    initialize(source)
    with TestClient(runtime.app_from_environment(source)) as client:
        assert client.get("/health/ready").status_code == 200


@pytest.mark.parametrize("component", ["postgres_version", "postgres_table", "clickhouse_table"])
def test_real_schema_damage_degrades_ready_but_not_live_and_recovers(deployment, component):
    source, _ = deployment
    settings = initialize(source)
    with TestClient(runtime.app_from_environment(source)) as client:
        assert client.get("/health/ready").status_code == 200
        if component == "clickhouse_table":
            with runtime.clickhouse_client(settings) as ch:
                ch.command("RENAME TABLE perf_metric_batches TO saved_batches")
        else:
            with psycopg.connect(settings.postgres_dsn.get_secret_value()) as pg:
                if component == "postgres_version":
                    pg.execute("UPDATE alembic_version SET version_num = 'unknown_revision'")
                else:
                    pg.execute("ALTER TABLE http_draft_versions RENAME TO saved_drafts")
        assert client.get("/health/ready").status_code == 503
        assert client.get("/health/live").status_code == 200
        if component == "clickhouse_table":
            with runtime.clickhouse_client(settings) as ch:
                ch.command("RENAME TABLE saved_batches TO perf_metric_batches")
        else:
            with psycopg.connect(settings.postgres_dsn.get_secret_value()) as pg:
                if component == "postgres_version":
                    pg.execute(
                        "UPDATE alembic_version SET version_num = %s",
                        (runtime.expected_postgres_heads()[0],),
                    )
                else:
                    pg.execute("ALTER TABLE saved_drafts RENAME TO http_draft_versions")
        assert client.get("/health/ready").status_code == 200


def test_real_control_plane_persists_across_application_restart_and_rejects_anonymous(deployment):
    source, token = deployment
    initialize(source)
    headers = {"Authorization": "Bearer " + token}
    # Existing request import/save/read endpoints, mounted by the runtime factory.
    path = "/api/v1/projects/p/http-request-drafts"
    with TestClient(runtime.app_from_environment(source)) as client:
        assert (
            client.post(
                path, json={"request_id": "req", "source": "https://example.test/items"}
            ).status_code
            == 401
        )
        response = client.post(
            path,
            json={"request_id": "req", "source": "https://example.test/items"},
            headers=headers,
        )
        assert response.status_code == 200
        draft = response.json()
        # Import performs no outbound network request.
        saved = client.put(
            "/api/v1/projects/p/apis/req/versions/1",
            json=draft,
            headers=headers,
        )
        assert saved.status_code == 200, saved.text
    with TestClient(runtime.app_from_environment(source)) as client:
        response = client.get("/api/v1/projects/p/apis/req/versions/1", headers=headers)
        assert response.status_code == 200
        assert response.json() == saved.json()
