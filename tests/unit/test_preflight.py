"""S001 behavioral acceptance tests; see docs/specs/001-local-preflight/spec.md."""

import json

import pytest
from pts_platform.preflight.models import ResourceState, RunRequest
from pts_platform.preflight.service import estimate_resources
from pydantic import ValidationError


def demand(**changes):
    return dict(cpu_millicores=100, memory_bytes=1024, request_rps=100, connections=10) | changes


def request(**changes):
    return RunRequest.model_validate(
        dict(
            run_id="new-run",
            duration_seconds=60,
            executor_mode="native",
            os="linux",
            arch="amd64",
            placements=[dict(node_id="n1", demand=demand())],
        )
        | changes
    )


def state(*, shared=True, reservations=(), environment_limits=None, host_changes=None, **changes):
    hosts = [
        dict(
            host_id="h1",
            capacity=dict(cpu_millicores=1000, memory_bytes=10240),
            max_active_runs=4,
        )
        | (host_changes or {})
    ]
    if not shared:
        hosts.append(hosts[0] | dict(host_id="h2"))
    nodes = [
        dict(
            node_id=name,
            physical_host_id="h2" if name == "n2" and not shared else "h1",
            capacity=dict(cpu_millicores=1000, memory_bytes=10240),
            max_active_runs=3,
            executor_modes=["native", "container"],
            os="linux",
            arch="amd64",
            healthy=True,
        )
        for name in ["n1", "n2"]
    ]
    return ResourceState.model_validate(
        dict(
            environment_limits=environment_limits or {},
            hosts=hosts,
            nodes=nodes,
            reservations=reservations,
        )
        | changes
    )


def reservation(node_id="n2", run_id="old-run", reservation_id="r1", **changes):
    return dict(
        reservation_id=reservation_id, run_id=run_id, node_id=node_id, demand=demand(**changes)
    )


def blockers(result):
    return {(b.code, b.scope, b.resource) for b in result.blockers}


@pytest.mark.parametrize(
    ("resource", "at_limit", "above_limit"),
    [("request_rps", 500, 500.01), ("connections", 1000, 1001)],
)
def test_local_limits_boundary(resource, at_limit, above_limit):
    for value, allowed in [(at_limit, True), (above_limit, False)]:
        result = estimate_resources(
            request(placements=[dict(node_id="n1", demand=demand(**{resource: value}))]), state()
        )
        assert result.allowed is allowed
        if not allowed:
            assert ("QUOTA_EXCEEDED", "run:new-run", resource) in blockers(result)


@pytest.mark.parametrize(("duration", "allowed"), [(1800, True), (1801, False)])
def test_local_limits_duration(duration, allowed):
    assert estimate_resources(request(duration_seconds=duration), state()).allowed is allowed


@pytest.mark.parametrize(
    ("limits", "request_changes"),
    [
        ({"max_request_rps": 99}, {"placements": [dict(node_id="n1", demand=demand())]}),
        ({"max_connections": 9}, {}),
        ({"max_duration_seconds": 59}, {}),
    ],
)
def test_environment_limits_cannot_be_overridden(limits, request_changes):
    result = estimate_resources(request(**request_changes), state(environment_limits=limits))
    assert not result.allowed
    assert any(b.code == "QUOTA_EXCEEDED" and b.scope == "run:new-run" for b in result.blockers)


def test_environment_limits_higher_than_local_do_not_relax_local_policy():
    result = estimate_resources(
        request(duration_seconds=1801), state(environment_limits={"max_duration_seconds": 7200})
    )
    assert not result.allowed


@pytest.mark.parametrize(
    ("resource", "old", "new"),
    [
        ("cpu_millicores", 901, 100),
        ("memory_bytes", 9217, 1024),
        ("request_rps", 401, 100),
        ("connections", 991, 10),
    ],
)
def test_shared_host_does_not_double_count_capacity(resource, old, new):
    result = estimate_resources(
        request(placements=[dict(node_id="n1", demand=demand(**{resource: new}))]),
        state(reservations=[reservation(**{resource: old})]),
    )
    assert not result.allowed
    assert any(b.scope == "host:h1" and b.resource == resource for b in result.blockers)


def test_shared_host_counts_all_new_placements_together():
    result = estimate_resources(
        request(
            placements=[dict(node_id=n, demand=demand(cpu_millicores=501)) for n in ["n1", "n2"]]
        ),
        state(),
    )
    assert ("INSUFFICIENT_RESOURCES", "host:h1", "cpu_millicores") in blockers(result)


def test_distinct_hosts_do_not_consume_each_others_capacity():
    result = estimate_resources(
        request(), state(shared=False, reservations=[reservation(cpu_millicores=1000)])
    )
    assert result.allowed
    assert [(h.host_id, h.cpu_millicores) for h in result.hosts] == [("h1", 900)]


def test_run_total_limit_applies_across_hosts():
    result = estimate_resources(
        request(placements=[dict(node_id=n, demand=demand(request_rps=251)) for n in ["n1", "n2"]]),
        state(shared=False),
    )
    assert ("QUOTA_EXCEEDED", "run:new-run", "request_rps") in blockers(result)


@pytest.mark.parametrize("resource", ["cpu_millicores", "memory_bytes"])
def test_node_budget_is_checked_even_when_host_has_room(resource):
    snapshot = state().model_dump()
    snapshot["nodes"][0]["capacity"][resource] = demand()[resource] - 1
    result = estimate_resources(request(), ResourceState.model_validate(snapshot))
    assert ("INSUFFICIENT_RESOURCES", "node:n1", resource) in blockers(result)


def test_node_exact_remaining_capacity_is_accepted():
    result = estimate_resources(
        request(),
        state(reservations=[reservation(node_id="n1", cpu_millicores=900, memory_bytes=9216)]),
    )
    assert result.allowed
    assert result.hosts[0].cpu_millicores == 0
    assert result.hosts[0].memory_bytes == 0


def test_active_runs_count_unique_runs_not_shards():
    result = estimate_resources(
        request(),
        state(
            host_changes={"max_active_runs": 2},
            reservations=[reservation(), reservation(node_id="n1", reservation_id="r2")],
        ),
    )
    assert result.allowed
    assert result.hosts[0].active_runs == 0


def test_active_runs_host_limit_blocks_new_run():
    result = estimate_resources(
        request(), state(host_changes={"max_active_runs": 1}, reservations=[reservation()])
    )
    assert ("INSUFFICIENT_RESOURCES", "host:h1", "active_runs") in blockers(result)


def test_active_runs_node_limit_blocks_new_run():
    snapshot = state(reservations=[reservation(node_id="n1")]).model_dump()
    snapshot["nodes"][0]["max_active_runs"] = 1
    result = estimate_resources(request(), ResourceState.model_validate(snapshot))
    assert ("INSUFFICIENT_RESOURCES", "node:n1", "active_runs") in blockers(result)


@pytest.mark.parametrize(
    ("changes", "resource"),
    [
        ({"healthy": False}, "health"),
        ({"os": "darwin"}, "os"),
        ({"arch": "arm64"}, "arch"),
        ({"executor_modes": ["kubernetes"]}, "executor_mode"),
    ],
)
def test_placement_incompatibility_is_explicit(changes, resource):
    snapshot = state().model_dump()
    snapshot["nodes"] = (snapshot["nodes"][0] | changes, snapshot["nodes"][1])
    result = estimate_resources(request(), ResourceState.model_validate(snapshot))
    assert not result.allowed
    assert any(b.scope == "node:n1" and b.resource == resource for b in result.blockers)


def test_placement_unknown_node_is_rejected():
    result = estimate_resources(
        request(placements=[dict(node_id="missing", demand=demand())]), state()
    )
    assert ("RUNNER_UNAVAILABLE", "node:missing", "node_id") in blockers(result)


def test_state_existing_run_id_requires_reconciliation():
    result = estimate_resources(request(run_id="old-run"), state(reservations=[reservation()]))
    assert ("STATE_CONFLICT", "run:old-run", "run_id") in blockers(result)


def test_shared_host_uses_stricter_host_quota():
    result = estimate_resources(request(), state(host_changes={"limits": {"max_request_rps": 99}}))
    assert ("QUOTA_EXCEEDED", "host:h1", "request_rps") in blockers(result)


def test_shared_host_uses_stricter_environment_quota_for_existing_load():
    result = estimate_resources(
        request(), state(environment_limits={"max_request_rps": 150}, reservations=[reservation()])
    )
    assert ("QUOTA_EXCEEDED", "host:h1", "request_rps") in blockers(result)


def test_preflight_is_pure_deterministic_and_reports_post_allocation_headroom():
    candidate, snapshot = request(), state(reservations=[reservation()])
    before = (candidate.model_dump_json(), snapshot.model_dump_json())
    first = estimate_resources(candidate, snapshot)
    assert first == estimate_resources(candidate, snapshot)
    assert before == (candidate.model_dump_json(), snapshot.model_dump_json())
    assert first.allowed
    assert first.hosts[0].model_dump() == dict(
        host_id="h1",
        cpu_millicores=800,
        memory_bytes=8192,
        request_rps=300,
        connections=980,
        active_runs=2,
    )


def test_all_blockers_are_returned_in_stable_order():
    result = estimate_resources(
        request(
            duration_seconds=1801,
            placements=[
                dict(
                    node_id="n1",
                    demand=demand(
                        request_rps=501,
                        connections=1001,
                        cpu_millicores=1001,
                        memory_bytes=10241,
                    ),
                )
            ],
        ),
        state(),
    )
    assert not result.allowed
    assert len(result.blockers) >= 7
    keys = [(b.scope, b.resource, b.code) for b in result.blockers]
    assert keys == sorted(keys)
    assert all(b.requested is not None and b.limit is not None for b in result.blockers)


def test_fractional_rates_at_decimal_boundary_are_not_falsely_rejected():
    result = estimate_resources(
        request(placements=[dict(node_id="n1", demand=demand(request_rps=0.1))]),
        state(
            host_changes={"limits": {"max_request_rps": 0.3}},
            reservations=[reservation(request_rps=0.2)],
        ),
    )
    assert result.allowed
    assert result.hosts[0].request_rps == 0


@pytest.mark.parametrize("field", ["cpu_millicores", "memory_bytes", "connections", "request_rps"])
@pytest.mark.parametrize("bad", [-1, True, "100", None, float("nan"), float("inf")])
def test_invalid_numeric_demand_is_rejected(field, bad):
    with pytest.raises(ValidationError):
        request(placements=[dict(node_id="n1", demand=demand(**{field: bad}))])


@pytest.mark.parametrize("bad", [0, -1, True, "60", 0.5])
def test_invalid_duration_is_rejected(bad):
    with pytest.raises(ValidationError):
        request(duration_seconds=bad)


@pytest.mark.parametrize(
    "changes",
    [
        {"run_id": ""},
        {"run_id": " "},
        {"executor_mode": "docker"},
        {"os": "windows"},
        {"arch": "x86_64"},
        {"placements": []},
        {"safety_override": True},
        {"placements": [dict(node_id="n1", demand=demand())] * 2},
    ],
)
def test_invalid_request_is_rejected(changes):
    with pytest.raises(ValidationError):
        request(**changes)


@pytest.mark.parametrize(
    "kind", ["host", "node", "reservation", "orphan-node", "orphan-reservation"]
)
def test_state_ambiguous_or_incomplete_ledger_is_rejected(kind):
    snapshot = state(reservations=[reservation()]).model_dump()
    if kind in {"host", "node", "reservation"}:
        key = dict(host="hosts", node="nodes", reservation="reservations")[kind]
        snapshot[key] += (snapshot[key][0],)
    elif kind == "orphan-node":
        snapshot["nodes"][0]["physical_host_id"] = "unknown"
    else:
        snapshot["reservations"][0]["node_id"] = "unknown"
    with pytest.raises(ValidationError):
        ResourceState.model_validate(snapshot)


def test_invalid_nested_fields_and_resource_capacity_are_rejected():
    snapshot = state().model_dump()
    snapshot["hosts"][0]["capacity"]["memory_bytes"] = 0
    snapshot["nodes"][0]["healthy"] = "true"
    snapshot["hosts"][0]["unauthorized_override"] = 5000
    with pytest.raises(ValidationError):
        ResourceState.model_validate(snapshot)


def test_invalid_models_cannot_be_mutated_after_validation():
    candidate = request()
    with pytest.raises(ValidationError):
        candidate.duration_seconds = 2000
    with pytest.raises(ValidationError):
        candidate.placements[0].demand.connections = 10000


def test_state_json_and_schema_round_trip():
    snapshot = state()
    assert ResourceState.model_validate_json(snapshot.model_dump_json()) == snapshot
    assert RunRequest.model_json_schema()["additionalProperties"] is False
    assert json.loads(request().model_dump_json())["placements"][0]["node_id"] == "n1"


def test_large_finite_rate_totals_reject_with_valid_json_instead_of_overflow():
    candidate = request(
        placements=[dict(node_id=n, demand=demand(request_rps=1e308)) for n in ["n1", "n2"]]
    )
    result = estimate_resources(candidate, state())
    assert not result.allowed
    assert "Infinity" not in result.model_dump_json()
    assert "NaN" not in result.model_dump_json()
    assert json.loads(result.model_dump_json())["allowed"] is False


def test_node_existing_reservations_cannot_borrow_idle_sibling_capacity():
    snapshot = state(reservations=[reservation(node_id="n1", cpu_millicores=450)]).model_dump()
    snapshot["nodes"][0]["capacity"]["cpu_millicores"] = 500
    result = estimate_resources(request(), ResourceState.model_validate(snapshot))
    assert ("INSUFFICIENT_RESOURCES", "node:n1", "cpu_millicores") in blockers(result)
    assert not any(b.scope == "host:h1" for b in result.blockers)


@pytest.mark.parametrize("mode", ["native", "container", "kubernetes"])
def test_placement_explicit_supported_executor_modes(mode):
    snapshot = state().model_dump()
    snapshot["nodes"][0]["executor_modes"] = [mode]
    assert estimate_resources(
        request(executor_mode=mode), ResourceState.model_validate(snapshot)
    ).allowed


def test_placement_order_does_not_change_resource_estimate():
    placements = [dict(node_id=n, demand=demand()) for n in ["n1", "n2"]]
    first = estimate_resources(request(placements=placements), state(shared=False))
    second = estimate_resources(request(placements=list(reversed(placements))), state(shared=False))
    assert first == second


def test_zero_rate_environment_does_not_allow_nonzero_load():
    snapshot = state(environment_limits={"max_request_rps": 0, "max_connections": 0})
    assert not estimate_resources(request(), snapshot).allowed
    paused = request(placements=[dict(node_id="n1", demand=demand(request_rps=0, connections=0))])
    assert estimate_resources(paused, snapshot).allowed
