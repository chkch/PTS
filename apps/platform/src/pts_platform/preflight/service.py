"""Pure resource estimation; no authorization, leases, network, or execution."""

import math
from dataclasses import dataclass, field
from decimal import Decimal

from .models import (
    Blocker,
    Capacity,
    Demand,
    HostRemaining,
    Limits,
    PreflightResult,
    ResourceState,
    RunRequest,
)


@dataclass
class _Usage:
    cpu_millicores: int = 0
    memory_bytes: int = 0
    request_rps: Decimal = Decimal(0)
    connections: int = 0
    run_ids: set[str] = field(default_factory=set)

    def add(self, demand: Demand, run_id: str) -> None:
        self.cpu_millicores += demand.cpu_millicores
        self.memory_bytes += demand.memory_bytes
        self.request_rps += Decimal(str(demand.request_rps))
        self.connections += demand.connections
        self.run_ids.add(run_id)


def _number(value: int | Decimal) -> int | float | str:
    if isinstance(value, int):
        return value
    numeric = float(value)
    # Finite individual inputs may have a sum outside the JSON float range.
    return numeric if math.isfinite(numeric) else str(value)


def _check(
    blockers: list[Blocker],
    scope: str,
    resource: str,
    requested: int | Decimal,
    limit: int | Decimal,
    code: str,
) -> None:
    if requested > limit:
        blockers.append(
            Blocker(
                code=code,
                scope=scope,
                resource=resource,
                requested=_number(requested),
                limit=_number(limit),
            )
        )


def _limits(*limits: Limits) -> Limits:
    return Limits(
        max_request_rps=min(item.max_request_rps for item in limits),
        max_connections=min(item.max_connections for item in limits),
        max_duration_seconds=min(item.max_duration_seconds for item in limits),
    )


def _check_load(
    blockers: list[Blocker],
    scope: str,
    usage: _Usage,
    limits: Limits,
    duration: int,
) -> None:
    for resource, requested, limit in [
        ("request_rps", usage.request_rps, Decimal(str(limits.max_request_rps))),
        ("connections", usage.connections, limits.max_connections),
        ("duration_seconds", duration, limits.max_duration_seconds),
    ]:
        _check(blockers, scope, resource, requested, limit, "QUOTA_EXCEEDED")


def _check_capacity(
    blockers: list[Blocker],
    scope: str,
    usage: _Usage,
    capacity: Capacity,
    max_runs: int,
) -> None:
    for resource, requested, limit in [
        ("cpu_millicores", usage.cpu_millicores, capacity.cpu_millicores),
        ("memory_bytes", usage.memory_bytes, capacity.memory_bytes),
        ("active_runs", len(usage.run_ids), max_runs),
    ]:
        _check(blockers, scope, resource, requested, limit, "INSUFFICIENT_RESOURCES")


def estimate_resources(request: RunRequest, state: ResourceState) -> PreflightResult:
    """Estimate against a trusted ledger; success is NOT authorization or a reservation."""
    if any(item.run_id == request.run_id for item in state.reservations):
        return PreflightResult(
            allowed=False,
            hosts=(),
            blockers=(
                Blocker(
                    code="STATE_CONFLICT",
                    scope=f"run:{request.run_id}",
                    resource="run_id",
                    requested=request.run_id,
                    limit="run_id must not have unreleased reservations",
                ),
            ),
        )

    blockers: list[Blocker] = []
    nodes = {node.node_id: node for node in state.nodes}
    hosts = {host.host_id: host for host in state.hosts}
    node_usage = {node_id: _Usage() for node_id in nodes}
    host_usage = {host_id: _Usage() for host_id in hosts}
    for reservation in state.reservations:
        node = nodes[reservation.node_id]
        node_usage[node.node_id].add(reservation.demand, reservation.run_id)
        host_usage[node.physical_host_id].add(reservation.demand, reservation.run_id)

    total = _Usage()
    affected_hosts: set[str] = set()
    effective_limits = _limits(Limits(), state.environment_limits)
    for placement in request.placements:
        total.add(placement.demand, request.run_id)
        scope = f"node:{placement.node_id}"
        node = nodes.get(placement.node_id)
        if node is None:
            blockers.append(
                Blocker(
                    code="RUNNER_UNAVAILABLE",
                    scope=scope,
                    resource="node_id",
                    requested=placement.node_id,
                    limit="registered node required",
                )
            )
            continue

        if not node.healthy:
            blockers.append(
                Blocker(
                    code="RUNNER_UNAVAILABLE",
                    scope=scope,
                    resource="health",
                    requested="unhealthy",
                    limit="healthy",
                )
            )
        for resource, desired, supported in [
            ("executor_mode", request.executor_mode, node.executor_modes),
            ("os", request.os, (node.os,)),
            ("arch", request.arch, (node.arch,)),
        ]:
            if desired not in supported:
                blockers.append(
                    Blocker(
                        code="ENGINE_CAPABILITY_UNSUPPORTED",
                        scope=scope,
                        resource=resource,
                        requested=desired,
                        limit=",".join(supported),
                    )
                )

        node_usage[node.node_id].add(placement.demand, request.run_id)
        host_usage[node.physical_host_id].add(placement.demand, request.run_id)
        affected_hosts.add(node.physical_host_id)
        _check_capacity(
            blockers, scope, node_usage[node.node_id], node.capacity, node.max_active_runs
        )

    _check_load(
        blockers, f"run:{request.run_id}", total, effective_limits, request.duration_seconds
    )
    remaining: list[HostRemaining] = []
    for host_id in sorted(affected_hosts):
        host = hosts[host_id]
        usage = host_usage[host_id]
        limits = _limits(effective_limits, host.limits)
        _check_load(blockers, f"host:{host_id}", usage, limits, request.duration_seconds)
        _check_capacity(blockers, f"host:{host_id}", usage, host.capacity, host.max_active_runs)
        remaining.append(
            HostRemaining(
                host_id=host_id,
                cpu_millicores=host.capacity.cpu_millicores - usage.cpu_millicores,
                memory_bytes=host.capacity.memory_bytes - usage.memory_bytes,
                request_rps=_number(Decimal(str(limits.max_request_rps)) - usage.request_rps),
                connections=limits.max_connections - usage.connections,
                active_runs=host.max_active_runs - len(usage.run_ids),
            )
        )

    return PreflightResult(
        allowed=not blockers,
        blockers=tuple(sorted(blockers, key=lambda item: (item.scope, item.resource, item.code))),
        hosts=tuple(remaining),
    )
