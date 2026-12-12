"""Immutable contracts for the trusted PostgreSQL lease ledger."""

from datetime import datetime
from typing import Annotated, Literal, Self

from pydantic import Field, StrictInt, StringConstraints, model_validator

from pts_platform.datasets.models import Allocation, Contract, DatasetMetadata, Positive, ReadPolicy
from pts_platform.preflight.models import Capacity

MAX_BIGINT = 2**63 - 1
Id = Annotated[
    str, StringConstraints(strict=True, min_length=1, max_length=128, pattern=r"^[^\s\x00]+$")
]
BigPositive = Annotated[StrictInt, Field(gt=0, le=MAX_BIGINT)]
BigCount = Annotated[StrictInt, Field(ge=0, le=MAX_BIGINT)]
TTL = Annotated[StrictInt, Field(ge=1, le=60)]
LeaseStatus = Literal["active", "stopped", "expired"]
LeaseEvent = Literal["reserved", "closed", "stop_requested"]
DatasetExhaustion = Literal["stop_run", "stop_chain"]


class LeaseError(ValueError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class LeaseKey(Contract):
    project_id: Id
    run_id: Id
    shard_id: Id
    attempt: BigPositive


class Resources(Capacity):
    cpu_millicores: BigPositive
    memory_bytes: BigPositive
    file_descriptors: BigCount = 0
    connections: BigCount = 0
    bandwidth_mbps: BigCount = 0


class DatasetDemand(Contract):
    metadata: DatasetMetadata
    rows: Positive
    # Preserve the request digest of reservations made before scheduling carried a policy.
    read_policy: ReadPolicy | None = Field(default=None, exclude_if=lambda policy: policy is None)

    @model_validator(mode="after")
    def postgres_key(self) -> Self:
        if self.metadata.ref.version > MAX_BIGINT or "\0" in self.metadata.ref.dataset_id:
            raise ValueError("DATASET_VERSION_INVALID")
        if self.read_policy is not None and self.read_policy.mode != "unique":
            raise ValueError("DATASET_POLICY_UNSUPPORTED")
        return self


class AccountDemand(Contract):
    pool_id: Id
    count: Annotated[StrictInt, Field(ge=1, le=10000)]


class ReservationRequest(Contract):
    key: LeaseKey
    node_id: Id
    resources: Resources
    ttl_seconds: TTL
    dataset: DatasetDemand | None = None
    accounts: AccountDemand | None = None
    chain_id: Id | None = Field(default=None, exclude_if=lambda chain_id: chain_id is None)


class Renewal(Contract):
    revision: BigPositive
    ttl_seconds: TTL


class RunnerRegistration(Contract):
    node_id: Id
    node_name: Annotated[
        str, StringConstraints(strict=True, min_length=1, max_length=128, pattern=r"^[^\p{Cc}]+$")
    ]
    agent_version: Id


class RegisteredRunner(Contract):
    runner_id: Id
    heartbeat_interval_seconds: Literal[5] = 5
    lease_ttl_seconds: Literal[15] = 15


class RunnerLease(Contract):
    key: LeaseKey
    fencing_token: BigPositive
    revision: BigCount
    expires_at: datetime
    stop_requested: bool = Field(default=False, exclude_if=lambda requested: not requested)


class LeaseGrant(Contract):
    key: LeaseKey
    node_id: Id
    fencing_token: BigPositive
    revision: BigCount
    expires_at: datetime
    status: LeaseStatus
    allocation: Allocation | None = None
    account_ids: tuple[Id, ...] = ()


class OutboxEvent(Contract):
    event_id: BigPositive
    event_type: LeaseEvent
    lease: LeaseGrant


class RunnerCommandDatasetInput(Contract):
    allocation: Allocation
    read_policy: ReadPolicy


class RunnerCommand(Contract):
    command_id: BigPositive
    event_type: LeaseEvent
    lease: RunnerLease
    dataset_input: RunnerCommandDatasetInput | None = Field(
        default=None, exclude_if=lambda dataset_input: dataset_input is None
    )
