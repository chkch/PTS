"""Immutable inputs for formal dataset execution and internal command replay."""

from typing import Literal, Self
from urllib.parse import urlsplit

from pydantic import model_validator

from pts_platform.datasets.execution import DatasetExecutionConfig
from pts_platform.datasets.models import ID, Contract, Digest
from pts_platform.execution_authorization import ExecutionAuthorization, ExecutionEnvironment
from pts_platform.http_spec.assets import HttpPublishedVersion, PublishedSnapshot
from pts_platform.http_spec.models import Snapshot, checksum

from .models import LeaseError, RunnerCommand


class _DatasetPlanInputs(Contract):
    schema_version: Literal[1] = 1
    dataset: DatasetExecutionConfig

    @model_validator(mode="after")
    def unique_rows(self) -> Self:
        if self.dataset.read_policy.mode != "unique":
            raise ValueError("DATASET_POLICY_UNSUPPORTED")
        return self


class DatasetExecutionPlan(_DatasetPlanInputs):
    """The complete immutable input for the single HTTP snapshot plan."""

    snapshot: Snapshot

    def target_origin(self, project_id: str) -> str:
        if (
            self.snapshot.payload.spec.project_id != project_id
            or self.dataset.dataset_ref.project_id != project_id
        ):
            raise LeaseError("PERMISSION_DENIED")
        url = self.snapshot.payload.config.base_url
        assert url is not None
        target = urlsplit(url)
        default_port = 443 if target.scheme == "https" else 80
        origin = f"{target.scheme}://{target.hostname}"
        if target.port is not None and target.port != default_port:
            origin = f"{origin}:{target.port}"
        return origin

    def authorization(
        self, project_id: str, environment: ExecutionEnvironment
    ) -> ExecutionAuthorization:
        origin = self.target_origin(project_id)
        return ExecutionAuthorization(
            environment=environment,
            plan_sha256=checksum(self.model_dump(mode="json")),
            target_origins=(origin,),
        )


class DatasetExecutionAdmission(Contract):
    environment: ExecutionEnvironment
    plan: DatasetExecutionPlan


class PublishedDatasetExecutionSelection(_DatasetPlanInputs):
    publication: HttpPublishedVersion


class DatasetExecutionAdmissionRequest(Contract):
    environment: ExecutionEnvironment
    plan: DatasetExecutionPlan | PublishedDatasetExecutionSelection


class PublishedDatasetExecutionPlan(DatasetExecutionPlan):
    """The server-resolved plan whose digest includes the fixed publication."""

    snapshot: PublishedSnapshot


class PublishedDatasetExecutionAdmission(DatasetExecutionAdmission):
    plan: PublishedDatasetExecutionPlan


class StagedDatasetCommand(RunnerCommand):
    submission: DatasetExecutionAdmission | PublishedDatasetExecutionAdmission


class ExecutionPlanBinding(Contract):
    actor_member_id: ID
    plan_sha256: Digest
    submission: DatasetExecutionAdmission | PublishedDatasetExecutionAdmission
