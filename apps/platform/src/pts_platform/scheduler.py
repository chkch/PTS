"""Trusted scheduler preparation for shards that consume immutable parameter files."""

from typing import Self

from pydantic import model_validator

from pts_platform.datasets.allocation import RowReader
from pts_platform.datasets.execution import DatasetExecutionConfig
from pts_platform.datasets.models import Contract, ReadPolicy
from pts_platform.datasets.storage import DatasetStore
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
from pts_platform.leases.plan import (
    DatasetExecutionAdmission,
    DatasetExecutionAdmissionRequest,
    DatasetExecutionPlan,
    SerialDatasetExecutionAdmissionRequest,
)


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
    if authorized_project != key.project_id:
        raise LeaseError("PERMISSION_DENIED")
    request = _dataset_reservation(
        store, config, key, node_id, resources, ttl_seconds, rows, accounts, chain_id
    )
    return RunnerDatasetInput(lease=ledger.reserve(request), read_policy=config.read_policy)


def reserve_dataset_plan(
    store: DatasetStore,
    ledger: PostgresLeaseStore,
    actor_member_id: Id,
    submission: DatasetExecutionAdmission
    | DatasetExecutionAdmissionRequest
    | SerialDatasetExecutionAdmissionRequest,
    *,
    key: LeaseKey,
    node_id: str,
    resources: Resources,
    ttl_seconds: int,
    rows: int,
    accounts: AccountDemand | None = None,
    chain_id: Id | None = None,
) -> RunnerDatasetInput:
    """Reserve a formal shard for the authenticated member supplied by trusted scheduling."""
    config = submission.plan.dataset
    if isinstance(submission.plan, DatasetExecutionPlan):
        submission.plan.authorization(key.project_id, submission.environment)
    request = _dataset_reservation(
        store, config, key, node_id, resources, ttl_seconds, rows, accounts, chain_id
    )
    lease = ledger.reserve_execution_plan(request, actor_member_id, submission)
    return RunnerDatasetInput(lease=lease, read_policy=config.read_policy)


def _dataset_reservation(
    store: DatasetStore,
    config: DatasetExecutionConfig,
    key: LeaseKey,
    node_id: str,
    resources: Resources,
    ttl_seconds: int,
    rows: int,
    accounts: AccountDemand | None,
    chain_id: Id | None,
) -> ReservationRequest:
    if key.project_id != config.dataset_ref.project_id:
        raise LeaseError("PERMISSION_DENIED")
    if config.read_policy.mode != "unique":
        raise LeaseError("DATASET_POLICY_UNSUPPORTED")
    metadata = store.read(key.project_id, config.dataset_ref).metadata
    return ReservationRequest(
        key=key,
        node_id=node_id,
        resources=resources,
        ttl_seconds=ttl_seconds,
        dataset=DatasetDemand(metadata=metadata, rows=rows, read_policy=config.read_policy),
        accounts=accounts,
        chain_id=chain_id,
    )
