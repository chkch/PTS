"""Trusted scheduler preparation for shards that consume immutable parameter files."""

from typing import Literal, Self
from urllib.parse import urlsplit

from pydantic import model_validator

from pts_platform.datasets.allocation import RowReader
from pts_platform.datasets.execution import DatasetExecutionConfig
from pts_platform.datasets.models import Contract, ReadPolicy
from pts_platform.datasets.storage import DatasetStore
from pts_platform.execution_authorization import ExecutionAuthorization, ExecutionEnvironment
from pts_platform.http_spec.models import Snapshot, checksum
from pts_platform.leases import (
    AccountDemand,
    DatasetDemand,
    LeaseError,
    LeaseGrant,
    LeaseKey,
    PostgresLeaseStore,
    ReservationRequest,
    Resources,
)
from pts_platform.leases.models import Id


class DatasetExecutionPlan(Contract):
    """The complete immutable input for the single HTTP snapshot plan."""

    schema_version: Literal[1] = 1
    snapshot: Snapshot
    dataset: DatasetExecutionConfig

    @model_validator(mode="after")
    def unique_rows(self) -> Self:
        if self.dataset.read_policy.mode != "unique":
            raise ValueError("DATASET_POLICY_UNSUPPORTED")
        return self

    def authorization(
        self, project_id: str, environment: ExecutionEnvironment
    ) -> ExecutionAuthorization:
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
        return ExecutionAuthorization(
            environment=environment,
            plan_sha256=checksum(self.model_dump(mode="json")),
            target_origins=(origin,),
        )


class DatasetExecutionAdmission(Contract):
    environment: ExecutionEnvironment
    plan: DatasetExecutionPlan


class RunnerDatasetInput(Contract):
    """Internal handoff from the scheduler to the assigned Runner."""

    lease: LeaseGrant
    read_policy: ReadPolicy

    @model_validator(mode="after")
    def consistent_allocation(self) -> Self:
        allocation = self.lease.allocation
        key = self.lease.key
        if (
            self.lease.status != "active"
            or allocation is None
            or allocation.dataset_ref.project_id != key.project_id
            or allocation.run_id != key.run_id
            or allocation.shard_id != key.shard_id
            or self.read_policy.mode != "unique"
        ):
            raise ValueError("DATASET_EXECUTION_INPUT_INVALID")
        return self

    def open_reader(self, store: DatasetStore, runner_id: str) -> RowReader:
        if self.lease.node_id != runner_id:
            raise LeaseError("RUNNER_LEASE_MISMATCH")
        allocation = self.lease.allocation
        assert allocation is not None
        config = DatasetExecutionConfig(
            dataset_ref=allocation.dataset_ref, read_policy=self.read_policy
        )
        return config.open_reader(store, self.lease.key.project_id, allocation)


def prepare_dataset_shard(
    store: DatasetStore,
    ledger: PostgresLeaseStore,
    authorized_project: str,
    config: DatasetExecutionConfig,
    *,
    key: LeaseKey,
    node_id: str,
    resources: Resources,
    ttl_seconds: int,
    rows: int,
    accounts: AccountDemand | None = None,
    chain_id: Id | None = None,
) -> RunnerDatasetInput:
    """Prepare a placement using a project already authorized by the control plane."""
    if authorized_project != key.project_id or authorized_project != config.dataset_ref.project_id:
        raise LeaseError("PERMISSION_DENIED")
    if config.read_policy.mode != "unique":
        raise LeaseError("DATASET_POLICY_UNSUPPORTED")
    metadata = store.read(authorized_project, config.dataset_ref).metadata
    lease = ledger.reserve(
        ReservationRequest(
            key=key,
            node_id=node_id,
            resources=resources,
            ttl_seconds=ttl_seconds,
            dataset=DatasetDemand(metadata=metadata, rows=rows, read_policy=config.read_policy),
            accounts=accounts,
            chain_id=chain_id,
        )
    )
    return RunnerDatasetInput(lease=lease, read_policy=config.read_policy)
