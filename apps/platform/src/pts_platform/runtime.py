"""Configured single-process control plane; importing this module starts no services."""

import ipaddress
import os
from collections.abc import Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

import clickhouse_connect
import psycopg
from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi.responses import JSONResponse
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator
from starlette.concurrency import run_in_threadpool

from pts_platform.control_plane import app_from_environment as control_plane_factory
from pts_platform.ingest import TelemetryIngest
from pts_platform.project_membership import PostgresProjectMembership
from pts_platform.secrets import ProjectSecretProvider
from pts_platform.version_storage import VersionTable

_CATALOG_KEYS = (
    "PTS_PROJECT_WRITERS_FILE",
    "PTS_PROJECT_MEMBERS_FILE",
    "PTS_EXECUTION_APPROVALS_FILE",
    "PTS_HTTP_DEBUG_FIXTURES_FILE",
    "PTS_RUN_PLACEMENTS_FILE",
)


class RuntimeConfigurationError(ValueError):
    """Fixed operational error; never expose driver messages or configuration bodies."""


class RuntimeDependencyError(RuntimeError):
    """Startup refused because required dependencies are not ready."""


class RuntimeSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    postgres_dsn: SecretStr = Field(repr=False)
    clickhouse_dsn: SecretStr = Field(repr=False)
    timeout_seconds: int = Field(default=3, ge=1, le=10, strict=True)
    host: str = "127.0.0.1"
    port: int = Field(default=3000, ge=1024, le=65535, strict=True)

    @field_validator("postgres_dsn")
    @classmethod
    def valid_postgres(cls, value):
        raw = value.get_secret_value()
        try:
            if not raw or len(raw) > 8192 or not conninfo_to_dict(raw).get("dbname"):
                raise ValueError
        except (psycopg.Error, ValueError):
            raise ValueError("POSTGRES_DSN_INVALID") from None
        return value

    @field_validator("clickhouse_dsn")
    @classmethod
    def valid_clickhouse(cls, value):
        raw = value.get_secret_value()
        try:
            url = urlsplit(raw)
            if (
                not raw
                or len(raw) > 8192
                or any(char in raw for char in "\r\n\x00")
                or url.scheme not in ("http", "https")
                or not url.hostname
                or url.query
                or url.fragment
                or (url.port is not None and not 1 <= url.port <= 65535)
            ):
                raise ValueError
        except ValueError:
            raise ValueError("CLICKHOUSE_DSN_INVALID") from None
        return value

    @field_validator("host")
    @classmethod
    def valid_host(cls, value):
        if value != "localhost":
            try:
                ipaddress.ip_address(value)
            except ValueError:
                raise ValueError("BIND_HOST_INVALID") from None
        return value

    @classmethod
    def from_environment(cls, environ: Mapping[str, str] | None = None):
        source = os.environ if environ is None else environ
        try:
            settings = cls(
                postgres_dsn=source.get("PTS_POSTGRES_DSN", ""),
                clickhouse_dsn=source.get("PTS_CLICKHOUSE_DSN", ""),
                timeout_seconds=int(source.get("PTS_DEPENDENCY_TIMEOUT_SECONDS", "3")),
                host=source.get("PTS_BIND_HOST", "127.0.0.1"),
                port=int(source.get("PTS_BIND_PORT", "3000")),
            )
            settings.control_environment(source)
        except (ValueError, TypeError):
            raise RuntimeConfigurationError("CONFIGURATION_INVALID") from None
        return settings

    def control_environment(self, source: Mapping[str, str]) -> dict[str, str]:
        """Use existing grants and one persistent DB, without mutating process environment."""
        dsn = self.postgres_dsn.get_secret_value()
        if (
            source.get("PTS_DATASET_DB")
            or any(
                source.get(key) not in (None, "", dsn)
                for key in ("PTS_DATASET_POSTGRES_DSN", "PTS_PROJECT_MEMBERSHIP_POSTGRES_DSN")
            )
            or not any(
                source.get(key) for key in ("PTS_PROJECT_WRITERS_FILE", "PTS_PROJECT_MEMBERS_FILE")
            )
        ):
            raise RuntimeConfigurationError("CONFIGURATION_INVALID")
        return {key: source[key] for key in _CATALOG_KEYS if source.get(key)} | {
            "PTS_DURABLE_EXECUTION_APPROVALS": "1",
            "PTS_DATASET_POSTGRES_DSN": make_conninfo(dsn, connect_timeout=self.timeout_seconds),
            "PTS_PROJECT_MEMBERSHIP_POSTGRES_DSN": make_conninfo(
                dsn, connect_timeout=self.timeout_seconds
            ),
        }


CLICKHOUSE_COLUMNS = {
    "project_id": "String",
    "run_id": "String",
    "workload_id": "String",
    "shard_id": "String",
    "attempt": "UInt32",
    "sequence": "UInt64",
    "payload": "String",
    "received_at": "DateTime('UTC')",
}


def migration_config(settings: RuntimeSettings | None = None) -> Config:
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).with_name("migrations")))
    if settings is not None:
        config.attributes["postgres_dsn"] = make_conninfo(
            settings.postgres_dsn.get_secret_value(), connect_timeout=settings.timeout_seconds
        )
    return config


def expected_postgres_heads() -> tuple[str, ...]:
    return tuple(sorted(ScriptDirectory.from_config(migration_config()).get_heads()))


def check_postgres(settings: RuntimeSettings) -> str:
    try:
        parameters = conninfo_to_dict(settings.postgres_dsn.get_secret_value())
        parameters["connect_timeout"] = settings.timeout_seconds
        parameters["options"] = (
            parameters.get("options", "")
            + f" -c statement_timeout={settings.timeout_seconds * 1000}"
            + " -c default_transaction_read_only=on"
        )
        with psycopg.connect(**parameters) as db:
            heads = tuple(
                sorted(
                    row[0]
                    for row in db.execute("SELECT version_num FROM alembic_version").fetchall()
                )
            )
            if heads != expected_postgres_heads():
                return "schema_mismatch"
            for layout in VersionTable:
                _, table, asset, metadata = layout.value
                # Every identifier is a fixed enum constant, never request/configuration data.
                db.execute(
                    f"SELECT project_id, {asset}, version, {metadata}, content FROM {table} LIMIT 0"
                )
            for table in (
                "project_member_roles",
                "project_membership_audit",
                "project_execution_approvals",
                "project_execution_audit",
                "resource_leases",
                "dataset_execution_plans",
                "runner_commands",
                "outbox_events",
            ):
                db.execute(f"SELECT * FROM {table} LIMIT 0")
            db.execute("SELECT command_id, identity FROM serial_step_identities LIMIT 0")
            db.execute("SELECT command_id, progress FROM serial_command_progress LIMIT 0")
            db.execute(
                "SELECT command_id, row_index, step_number, revision, identity, "
                "connection_authorized, succeeded, progress FROM serial_step_receipts LIMIT 0"
            )
        return "ok"
    except (psycopg.errors.UndefinedTable, psycopg.errors.UndefinedColumn):
        return "schema_mismatch"
    except Exception:
        return "unavailable"


def clickhouse_client(settings: RuntimeSettings):
    return clickhouse_connect.get_client(
        dsn=settings.clickhouse_dsn.get_secret_value(),
        connect_timeout=settings.timeout_seconds,
        send_receive_timeout=settings.timeout_seconds,
        autogenerate_session_id=False,
    )


def check_clickhouse(settings: RuntimeSettings) -> str:
    try:
        with clickhouse_client(settings) as client:
            columns = dict(
                client.query(
                    "SELECT name, type FROM system.columns "
                    "WHERE database = currentDatabase() AND table = 'perf_metric_batches'"
                ).result_rows
            )
            engines = client.query(
                "SELECT engine FROM system.tables "
                "WHERE database = currentDatabase() AND name = 'perf_metric_batches'"
            ).result_rows
            if any(
                columns.get(name) != kind for name, kind in CLICKHOUSE_COLUMNS.items()
            ) or engines != [("MergeTree",)]:
                return "schema_mismatch"
        return "ok"
    except Exception:
        return "unavailable"


def check_dependencies(settings: RuntimeSettings) -> dict[str, str]:
    return {"postgres": check_postgres(settings), "clickhouse": check_clickhouse(settings)}


def app_from_environment(environ: Mapping[str, str] | None = None):
    source = os.environ if environ is None else environ
    settings = RuntimeSettings.from_environment(source)
    try:
        if not expected_postgres_heads():
            raise ValueError
        app = control_plane_factory(settings.control_environment(source))
        service = getattr(app.state, "run_service", None)
        if service is not None:

            def report(scope, expected):
                with clickhouse_client(settings) as client:
                    return TelemetryIngest(client).report(scope, expected_producers=expected)

            service.configure_results(report)
        if source.get("PTS_SECRETS_FILE"):
            if not source.get("PTS_PROJECT_MEMBERS_FILE"):
                raise ValueError("secret resolution requires member identities")
            app.state.secret_provider = ProjectSecretProvider(
                Path(source["PTS_SECRETS_FILE"]),
                Path(source["PTS_PROJECT_MEMBERS_FILE"]),
                PostgresProjectMembership(
                    settings.control_environment(source)["PTS_PROJECT_MEMBERSHIP_POSTGRES_DSN"]
                ),
            )
            if service is not None:
                service.configure_secrets(app.state.secret_provider)
    except (OSError, ValueError, RecursionError):
        raise RuntimeConfigurationError("CONFIGURATION_INVALID") from None
    app.state.runtime_settings = settings
    app.state.started = False
    previous_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application):
        async with previous_lifespan(application):
            checks = await run_in_threadpool(check_dependencies, settings)
            if any(value != "ok" for value in checks.values()):
                raise RuntimeDependencyError("DEPENDENCIES_NOT_READY")
            application.state.started = True
            try:
                yield
            finally:
                application.state.started = False

    app.router.lifespan_context = lifespan

    @app.get("/health/live", include_in_schema=False)
    def live():
        return {"status": "alive"}

    @app.get("/health/ready", include_in_schema=False)
    def ready():
        if not app.state.started:
            return JSONResponse({"status": "starting"}, status_code=503)
        checks = check_dependencies(settings)
        healthy = all(value == "ok" for value in checks.values())
        return JSONResponse(
            {"status": "ready" if healthy else "not_ready", "checks": checks},
            status_code=200 if healthy else 503,
        )

    return app
