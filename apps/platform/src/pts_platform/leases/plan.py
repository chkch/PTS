"""Immutable inputs for formal dataset execution and internal command replay."""

from typing import Annotated, Literal, Self

from pydantic import Field, StrictInt, model_validator

from pts_platform.datasets.execution import DatasetExecutionConfig
from pts_platform.datasets.models import ID, Contract, Digest, Positive
from pts_platform.execution_authorization import (
    ExecutionAuthorization,
    ExecutionEnvironment,
    target_origin,
)
from pts_platform.http_spec.assets import HttpPublishedVersion, PublishedSnapshot
from pts_platform.http_spec.models import Snapshot, checksum
from pts_platform.http_spec.scenarios import (
    SerialHttpScenarioSnapshot,
    serial_execution_authorization,
)

from .models import MAX_BIGINT, LeaseError, RunnerCommand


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
        return target_origin(url)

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


class SerialStepSelection(Contract):
    scenario_id: ID
    version: Positive
    content_sha256: Digest
    snapshot_digest: Digest
    step_number: Annotated[StrictInt, Field(ge=1, le=100)]


class StagedSerialStepIdentity(SerialStepSelection):
    """Trusted metadata for one step of a fixed serial scenario."""

    plan_kind: Literal["serial"] = "serial"
    project_id: ID
    environment: ExecutionEnvironment
    node_id: ID
    command_id: Annotated[StrictInt, Field(ge=1, le=MAX_BIGINT)]
    fencing_token: Annotated[StrictInt, Field(ge=1, le=MAX_BIGINT)]
    actor_member_id: ID
    command_plan_sha256: Digest
    plan_sha256: Digest
    step_sha256: Digest


class SerialScenarioVersion(Contract):
    """Pinned immutable scenario reference; no caller-supplied execution snapshot."""

    project_id: ID
    scenario_id: ID
    version: Positive
    content_sha256: Digest
    snapshot_digest: Digest


class SerialDatasetExecutionSelection(_DatasetPlanInputs):
    kind: Literal["serial"] = "serial"
    scenario: SerialScenarioVersion

    @model_validator(mode="after")
    def same_project(self) -> Self:
        if self.scenario.project_id != self.dataset.dataset_ref.project_id:
            raise ValueError("serial plan inputs must belong to one project")
        return self


class SerialDatasetExecutionPlan(_DatasetPlanInputs):
    """Complete fixed scenario AND parameter reference covered by one approval digest."""

    kind: Literal["serial"] = "serial"
    snapshot: SerialHttpScenarioSnapshot

    @model_validator(mode="after")
    def same_project(self) -> Self:
        if self.snapshot.payload.project_id != self.dataset.dataset_ref.project_id:
            raise ValueError("serial plan inputs must belong to one project")
        return self

    def authorization(
        self, project_id: str, environment: ExecutionEnvironment
    ) -> ExecutionAuthorization:
        if self.snapshot.payload.project_id != project_id:
            raise LeaseError("PERMISSION_DENIED")
        scenario = serial_execution_authorization(self.snapshot, environment)
        return ExecutionAuthorization(
            environment=environment,
            plan_sha256=checksum(self.model_dump(mode="json")),
            target_origins=scenario.target_origins,
        )

    def reference(self) -> SerialScenarioVersion:
        payload = self.snapshot.payload
        return SerialScenarioVersion(
            project_id=payload.project_id,
            scenario_id=payload.scenario_id,
            version=payload.version,
            content_sha256=payload.content_sha256,
            snapshot_digest=self.snapshot.digest,
        )


class SerialDatasetExecutionAdmission(Contract):
    environment: ExecutionEnvironment
    plan: SerialDatasetExecutionPlan


class SerialDatasetExecutionAdmissionRequest(Contract):
    environment: ExecutionEnvironment
    plan: SerialDatasetExecutionSelection


class SerialExecutionPlanBinding(Contract):
    actor_member_id: ID
    plan_sha256: Digest
    submission: SerialDatasetExecutionAdmission


class StagedSerialDatasetCommand(RunnerCommand):
    submission: SerialDatasetExecutionAdmission
