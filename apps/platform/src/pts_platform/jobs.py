"""Project-authorized finite HTTP job placement using the existing formal lease ledger."""

from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Annotated

import psycopg
from fastapi.openapi.utils import get_openapi
from psycopg.rows import dict_row
from pydantic import Field, StrictBool, StrictInt, TypeAdapter

from pts_platform.datasets.models import Contract
from pts_platform.datasets.parser import DatasetError
from pts_platform.datasets.storage import PostgresDatasetVersionStore
from pts_platform.execution_authorization import ExecutionEnvironment
from pts_platform.http_spec.assets import HttpDraftVersionError, HttpDraftVersionStore
from pts_platform.http_spec.runtime import prepare_request, runtime_secret_references
from pts_platform.ingest import IngestScope
from pts_platform.job_results import judge_http_result
from pts_platform.leases import LeaseError, LeaseKey, PostgresLeaseStore, Resources
from pts_platform.leases.models import Id
from pts_platform.leases.plan import (
    DatasetExecutionAdmissionRequest,
    PublishedDatasetExecutionPlan,
    PublishedDatasetExecutionSelection,
)
from pts_platform.metrics.summary import Aggregate
from pts_platform.project_membership import MemberCatalogUnavailable, execution_member_roles
from pts_platform.scheduler import reserve_dataset_plan
from pts_platform.secrets import ProjectSecretProvider


class RunPlacement(Contract):
    project_id: Id
    node_id: Id
    resources: Resources
    ttl_seconds: Annotated[StrictInt, Field(ge=5, le=60)] = 15
    max_rows: Annotated[StrictInt, Field(ge=1, le=20)] = 20
    secret_execution: StrictBool = False


class HttpRunSubmission(Contract):
    environment: ExecutionEnvironment
    plan: PublishedDatasetExecutionSelection
    rows: Annotated[StrictInt, Field(ge=1, le=20)] = 1


class JobError(ValueError):
    def __init__(self, status: int, code: str):
        super().__init__(code)
        self.status = status


def install_job_schema(app):
    """Expose the manually streamed request schema without pre-reading unauthorized bodies."""

    def openapi():
        if app.openapi_schema is None:
            schema = get_openapi(title=app.title, version=app.version, routes=app.routes)
            model = HttpRunSubmission.model_json_schema(ref_template="#/components/schemas/{model}")
            components = schema.setdefault("components", {}).setdefault("schemas", {})
            components.update(model.pop("$defs", {}))
            components["HttpRunSubmission"] = model
            app.openapi_schema = schema
        return app.openapi_schema

    app.openapi = openapi


class HttpRunService:
    def __init__(
        self,
        dsn: str,
        members_file: str,
        placements: tuple[RunPlacement, ...],
        drafts: HttpDraftVersionStore,
    ):
        self._dsn = dsn
        self._placements = {p.project_id: p for p in placements}
        if len(self._placements) != len(placements):
            raise ValueError("duplicate run placement")
        self._ledger = PostgresLeaseStore(
            dsn, execution_members=partial(execution_member_roles, members_file)
        )
        self._store = PostgresDatasetVersionStore(dsn)
        self._drafts = drafts
        self._reporter = None
        self._secret_provider = None

    def configure_secrets(self, provider: ProjectSecretProvider):
        self._secret_provider = provider

    def configure_results(self, reporter: Callable[[IngestScope, set[tuple[str, int]]], Aggregate]):
        self._reporter = reporter

    @classmethod
    def from_file(cls, dsn, members_file, path: str, drafts):
        from pts_platform.http_spec.models import strict_json

        with Path(path).open("rb") as source:
            raw = source.read(64 * 1024 + 1)
        if len(raw) > 64 * 1024:
            raise ValueError("run placement limit exceeded")
        placements = TypeAdapter(tuple[RunPlacement, ...]).validate_python(
            strict_json(raw.decode())
        )
        return cls(dsn, members_file, placements, drafts)

    def submit(self, project: str, run: str, actor: str, submission: HttpRunSubmission) -> dict:
        placement = self._placements.get(project)
        if placement is None:
            raise JobError(503, "RUN_PLACEMENT_UNAVAILABLE")
        if submission.rows > placement.max_rows:
            raise JobError(422, "RUN_ROW_LIMIT_EXCEEDED")
        reference = submission.plan.publication
        if (
            reference.project_id != project
            or submission.plan.dataset.dataset_ref.project_id != project
        ):
            raise JobError(403, "PERMISSION_DENIED")
        try:
            snapshot = self._drafts.snapshot_published(
                project, reference.request_id, reference.version, reference.content_sha256
            )
            # J01 supports the existing finite Native HTTP executor. Reject unsupported plans
            # before reserving capacity; Secret-bearing Runner handoff is a later D08 slice.
            from pts_platform.datasets.native_plan import validate_finite_http_snapshot

            try:
                validate_finite_http_snapshot(
                    snapshot,
                    secret_refs=placement.secret_execution and self._secret_provider is not None,
                )
            except ValueError:
                raise JobError(422, "RUN_EXECUTOR_CAPABILITY_UNSUPPORTED") from None
            if runtime_secret_references(snapshot):
                plan = PublishedDatasetExecutionPlan(
                    snapshot=snapshot, dataset=submission.plan.dataset
                )
                try:
                    resolver = self._secret_provider.bind(actor, plan, submission.environment)
                    prepare_request(snapshot, {}, secret_resolver=resolver)
                except ValueError:
                    raise JobError(403, "SECRET_ACCESS_DENIED") from None
            reserve_dataset_plan(
                self._store,
                self._ledger,
                actor,
                DatasetExecutionAdmissionRequest.model_validate(
                    {
                        "environment": submission.environment,
                        "plan": submission.plan.model_dump(mode="json"),
                    }
                ),
                key=LeaseKey(project_id=project, run_id=run, shard_id="http", attempt=1),
                node_id=placement.node_id,
                resources=placement.resources,
                ttl_seconds=placement.ttl_seconds,
                rows=submission.rows,
            )
            # Acceptance is owned by PG, independent of later CH query availability.
            return self._view(project, run, self._row(project, run))
        except JobError:
            raise
        except (DatasetError, HttpDraftVersionError) as exc:
            if str(exc).endswith("STORAGE_UNAVAILABLE"):
                raise JobError(503, "RUN_STORAGE_UNAVAILABLE") from None
            raise JobError(422, "RUN_ASSET_INVALID") from exc
        except LeaseError as exc:
            if exc.code in ("PERMISSION_DENIED", "EXECUTION_NOT_APPROVED"):
                raise JobError(403, exc.code) from None
            raise JobError(409, "RUN_RESERVATION_REJECTED") from None
        except (psycopg.Error, MemberCatalogUnavailable):
            raise JobError(503, "RUN_STORAGE_UNAVAILABLE") from None

    def _row(self, project: str, run: str) -> dict:
        try:
            with psycopg.connect(self._dsn, row_factory=dict_row) as db:
                db.execute("SET LOCAL statement_timeout = '3s'")
                row = db.execute(
                    """
                    SELECT l.fencing_token, l.status, l.expires_at, l.stop_requested,
                           p.plan_sha256, p.environment, p.plan, l.dataset_exhaustion,
                           d.start_row, d.end_row, d.read_policy, d.dataset_id, d.version,
                           d.content_sha256, d.schema_sha256,
                           clock_timestamp() >= l.expires_at AS elapsed,
                           EXISTS (SELECT 1 FROM runner_commands c
                                   JOIN outbox_events e USING (event_id)
                                   WHERE e.fencing_token = l.fencing_token
                                   AND c.formal AND c.acknowledged_at IS NOT NULL) AS acknowledged
                    FROM resource_leases l JOIN dataset_execution_plans p USING (fencing_token)
                    JOIN dataset_allocations d USING (fencing_token)
                    WHERE l.project_id = %s AND l.run_id = %s AND l.shard_id = 'http'
                      AND l.attempt = 1
                    """,
                    (project, run),
                ).fetchone()
        except psycopg.Error:
            raise JobError(503, "RUN_STORAGE_UNAVAILABLE") from None
        if row is None:
            raise JobError(404, "RUN_NOT_FOUND")
        return row

    @staticmethod
    def _view(project: str, run: str, row: dict) -> dict:
        state = row["status"]
        if state == "active":
            state = (
                "expired_unconfirmed"
                if row["elapsed"]
                else "stop_requested"
                if row["stop_requested"]
                else "acknowledged"
                if row["acknowledged"]
                else "reserved"
            )
        return {
            "run_id": run,
            "project_id": project,
            "state": state,
            "plan_sha256": row["plan_sha256"],
            "environment": row["environment"],
            "fencing_token": row["fencing_token"],
            "expires_at": row["expires_at"].isoformat(),
            "result": "pending",
        }

    def get(self, project: str, run: str) -> dict:
        row = self._row(project, run)
        view = self._view(project, run, row)
        if self._reporter is not None:
            if row["status"] != "active":
                judged = self._result(project, run, row)
                view.update(result=judged["result"], reason=judged["reason"])
            else:
                view["result"] = "INCONCLUSIVE" if row["elapsed"] else "PENDING"
        return view

    def get_result(self, project: str, run: str) -> dict:
        return self._result(project, run, self._row(project, run))

    def _result(self, project: str, run: str, row: dict) -> dict:
        if self._reporter is None:
            raise JobError(503, "RUN_RESULTS_UNCONFIGURED")
        try:
            plan = PublishedDatasetExecutionPlan.model_validate(row["plan"])
            reference = {
                "project_id": project,
                "dataset_id": row["dataset_id"],
                "version": row["version"],
                "content_sha256": row["content_sha256"],
                "schema_sha256": row["schema_sha256"],
            }
            if (
                plan.authorization(project, row["environment"]).plan_sha256 != row["plan_sha256"]
                or plan.dataset.dataset_ref.model_dump(mode="json") != reference
                or plan.dataset.read_policy.model_dump(mode="json") != row["read_policy"]
            ):
                raise ValueError
        except (ValueError, LeaseError):
            raise JobError(503, "RUN_PLAN_INVALID") from None
        try:
            report = self._reporter(
                IngestScope(project_id=project, run_id=run, workload_id="http"), {("http", 1)}
            )
            if not isinstance(report, Aggregate):
                raise ValueError
        except Exception:
            raise JobError(503, "RUN_METRICS_UNAVAILABLE") from None
        rows = row["end_row"] - row["start_row"]
        result, reason = judge_http_result(
            status=row["status"],
            elapsed=row["elapsed"],
            expected_rows=rows,
            metrics=report,
            exhausted=row["dataset_exhaustion"] == plan.dataset.read_policy.exhaustion,
        )
        view = self._view(project, run, row)
        view.update(result=result, reason=reason, expected_rows=rows)
        view["metrics"] = {
            name: getattr(report, name)
            for name in (
                "scheduled",
                "sent",
                "completed",
                "success",
                "failed",
                "timeout",
                "dropped",
                "duration_count",
                "incomplete",
            )
        } | {
            "art_us": report.art_us,
            "p95_us": report.quantile(0.95),
            "watermark": report.watermark.isoformat() if report.watermark else None,
        }
        return view
