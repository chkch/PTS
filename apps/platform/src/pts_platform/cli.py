"""CLI for the single-process control plane and explicit deployment migrations."""

import argparse
import json

import uvicorn
from alembic import command

from pts_platform.ingest import TelemetryIngest
from pts_platform.runtime import (
    RuntimeConfigurationError,
    RuntimeSettings,
    app_from_environment,
    check_dependencies,
    clickhouse_client,
    migration_config,
)


def report(checks):
    ready = all(value == "ok" for value in checks.values())
    print(json.dumps({"status": "ready" if ready else "not_ready", "checks": checks}))
    return 0 if ready else 1


def failure(code, exit_code=1):
    print(json.dumps({"status": "error", "code": code}))
    return exit_code


def main(argv=None):
    parser = argparse.ArgumentParser(description="PTS single-process control plane")
    subcommands = parser.add_subparsers(dest="command", required=True)
    subcommands.add_parser("serve", help="Start the configured ASGI service; never auto-migrate")
    subcommands.add_parser("check", help="Check configuration and actual PG/CH readiness")
    subcommands.add_parser("migrate", help="Explicitly apply PG migrations and initialize CH")
    args = parser.parse_args(argv)
    try:
        if args.command == "migrate":
            settings = RuntimeSettings.from_environment()
        else:
            app = app_from_environment()
            settings = app.state.runtime_settings
    except RuntimeConfigurationError:
        return failure("CONFIGURATION_INVALID", 2)
    if args.command == "migrate":
        try:
            command.upgrade(migration_config(settings), "head")
        except Exception:
            return failure("POSTGRES_MIGRATION_FAILED")
        try:
            with clickhouse_client(settings) as client:
                TelemetryIngest(client).initialize()
        except Exception:
            # PG may already be upgraded. Repair the dependency and retry idempotently.
            return failure("CLICKHOUSE_MIGRATION_FAILED")
        return report(check_dependencies(settings))
    if args.command == "check":
        return report(check_dependencies(settings))
    uvicorn.run(
        app,
        host=settings.host,
        port=settings.port,
        lifespan="on",
        access_log=False,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
