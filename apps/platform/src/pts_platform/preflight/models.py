"""Strict, immutable contracts for trusted resource snapshots and run requests."""

from typing import Annotated, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    StringConstraints,
    model_validator,
)

Identifier = Annotated[
    str, StringConstraints(strict=True, min_length=1, max_length=128, pattern=r"^\S+$")
]
PositiveInt = Annotated[StrictInt, Field(gt=0)]
Count = Annotated[StrictInt, Field(ge=0)]
Rate = Annotated[StrictFloat, Field(ge=0, allow_inf_nan=False)]
ExecutorMode = Literal["native", "container", "kubernetes"]
OperatingSystem = Literal["darwin", "linux"]
Architecture = Literal["arm64", "amd64"]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, validate_default=True)


class Limits(Contract):
    max_request_rps: Rate = 500
    max_connections: Count = 1000
    max_duration_seconds: PositiveInt = 1800


class Capacity(Contract):
    cpu_millicores: PositiveInt
    memory_bytes: PositiveInt


class Demand(Capacity):
    request_rps: Rate = 0
    connections: Count = 0


class Placement(Contract):
    node_id: Identifier
    demand: Demand


class RunRequest(Contract):
    run_id: Identifier
    duration_seconds: PositiveInt
    executor_mode: ExecutorMode
    os: OperatingSystem
    arch: Architecture
    placements: Annotated[tuple[Placement, ...], Field(min_length=1)]

    @model_validator(mode="after")
    def unique_placements(self) -> Self:
        _unique([p.node_id for p in self.placements], "placement node_id")
        return self


class HostBudget(Contract):
    host_id: Identifier
    capacity: Capacity
    max_active_runs: PositiveInt
    limits: Limits = Limits()


class NodeBudget(Contract):
    node_id: Identifier
    physical_host_id: Identifier
    capacity: Capacity
    max_active_runs: PositiveInt
    executor_modes: Annotated[tuple[ExecutorMode, ...], Field(min_length=1)]
    os: OperatingSystem
    arch: Architecture
    healthy: StrictBool


class Reservation(Contract):
    reservation_id: Identifier
    run_id: Identifier
    node_id: Identifier
    demand: Demand


class ResourceState(Contract):
    """Server-authenticated budgets and all unreleased reservations, never user claims."""

    environment_limits: Limits
    hosts: tuple[HostBudget, ...]
    nodes: tuple[NodeBudget, ...]
    reservations: tuple[Reservation, ...] = ()

    @model_validator(mode="after")
    def consistent_ledger(self) -> Self:
        _unique([h.host_id for h in self.hosts], "host_id")
        _unique([n.node_id for n in self.nodes], "node_id")
        _unique([r.reservation_id for r in self.reservations], "reservation_id")
        hosts = {h.host_id for h in self.hosts}
        nodes = {n.node_id for n in self.nodes}
        if any(n.physical_host_id not in hosts for n in self.nodes):
            raise ValueError("every node must reference a known physical host")
        if any(r.node_id not in nodes for r in self.reservations):
            raise ValueError("every reservation must reference a known node")
        return self


class Blocker(Contract):
    code: Literal[
        "QUOTA_EXCEEDED",
        "INSUFFICIENT_RESOURCES",
        "RUNNER_UNAVAILABLE",
        "ENGINE_CAPABILITY_UNSUPPORTED",
        "STATE_CONFLICT",
    ]
    scope: str
    resource: str
    requested: int | float | str
    limit: int | float | str


class HostRemaining(Contract):
    host_id: Identifier
    cpu_millicores: int
    memory_bytes: int
    request_rps: float | str
    connections: int
    active_runs: int


class PreflightResult(Contract):
    allowed: bool
    blockers: tuple[Blocker, ...]
    hosts: tuple[HostRemaining, ...]


def _unique(values: list[str], label: str) -> None:
    if len(values) != len(set(values)):
        raise ValueError(f"duplicate {label}")
