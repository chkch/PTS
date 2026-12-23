"""CLI for the single-process control plane and explicit deployment migrations."""

import argparse
import json
import os
from pathlib import Path

import uvicorn
from alembic import command
from psycopg.conninfo import make_conninfo

from pts_platform.execution_approvals import load_approvals
from pts_platform.identities import manage_identity
from pts_platform.ingest import TelemetryIngest
from pts_platform.project_membership import PostgresProjectMembership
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
    identity = subcommands.add_parser("identity", help="Manage operator-owned local identities")
    identity.add_argument("action", choices=("create", "rotate", "enable", "disable", "list"))
    identity.add_argument("member_id", nargs="?")
    identity.add_argument("--file", default=os.environ.get("PTS_PROJECT_MEMBERS_FILE"))
    identity.add_argument("--project")
    identity.add_argument("--role", choices=("admin", "editor", "operator", "viewer"))
    identity.add_argument("--expires-at")
    approvals = subcommands.add_parser("approvals", help="Replace one project's durable approvals")
    approvals.add_argument("project_id")
    approvals.add_argument("file", type=Path)
    args = parser.parse_args(argv)
    if args.command == "approvals":
        try:
            inventory = load_approvals(args.file, args.project_id)
            dsn = make_conninfo(os.environ["PTS_POSTGRES_DSN"], connect_timeout=3)
            PostgresProjectMembership(dsn).replace_execution_approvals(args.project_id, inventory)
        except Exception:
            return failure("APPROVAL_CONFIGURATION_FAILED", 2)
        print(json.dumps({"project_id": args.project_id, "approval_count": len(inventory)}))
        return 0
    if args.command == "identity":
        try:
            if not args.file or (args.action != "list" and not args.member_id):
                raise ValueError
            if bool(args.project) != bool(args.role) or (
                args.action != "create" and (args.project or args.expires_at)
            ):
                raise ValueError
            result = manage_identity(
                Path(args.file),
                args.action,
                args.member_id,
                roles={args.project: args.role} if args.project else {},
                expires=args.expires_at,
            )
        except (OSError, ValueError, RecursionError):
            return failure("IDENTITY_CONFIGURATION_INVALID", 2)
        print(json.dumps(result))
        return 0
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
