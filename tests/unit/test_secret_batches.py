"""Batch resolution uses a single current inventory and full-plan authorization."""

import json
from types import SimpleNamespace

import pytest
import test_serial_plan as plan_tests
from pts_platform.http_spec.models import SecretRef
from pts_platform.leases.plan import SerialDatasetExecutionPlan
from pts_platform.secrets import ProjectSecretProvider, SecretAccessDenied

serial_snapshot = plan_tests.serial_snapshot
A = SecretRef(secret_id="first", version=1)
B = SecretRef(secret_id="second", version=1)
C = SecretRef(secret_id="next-step-only", version=2)


@pytest.fixture
def batch(tmp_path, serial_snapshot, monkeypatch):
    path = tmp_path / "secrets.json"
    entries = [
        {"project_id": "p1", "environment": "SIT", "ref": ref.model_dump(), "value": ref.secret_id}
        for ref in (A, B, C)
    ]
    path.write_text(json.dumps(entries))
    path.chmod(0o600)
    calls = {"catalog": 0, "approval": [], "inventory": 0}
    state = {"active": True, "decision": "authorized"}

    def catalog(_):
        calls["catalog"] += 1
        return [
            SimpleNamespace(
                member_id="operator",
                active=lambda: state["active"],
                project_roles={"p1": "operator"},
            )
        ]

    def decision(*args):
        calls["approval"].append(args)
        return state["decision"]

    monkeypatch.setattr("pts_platform.secrets.read_project_members", catalog)
    provider = ProjectSecretProvider(
        path, tmp_path / "members.json", SimpleNamespace(record_execution_decision=decision)
    )
    read = provider._entries

    def inventory():
        calls["inventory"] += 1
        return read()

    monkeypatch.setattr(provider, "_entries", inventory)
    snapshot = serial_snapshot(
        first_config={
            "headers": [
                {"name": "x-a", "value": A.model_dump()},
                {"name": "x-b", "value": B.model_dump()},
            ]
        },
        last_config={"headers": [{"name": "x-c", "value": C.model_dump()}]},
    )
    plan = SerialDatasetExecutionPlan(snapshot=snapshot, dataset=plan_tests.dataset())
    return provider, plan, path, entries, calls, state


def test_serial_batch_reads_inventory_and_approves_complete_plan_once_per_call(batch):
    provider, plan, _, _, calls, _ = batch
    resolver = provider.bind_serial("operator", plan, "SIT", 1)
    assert resolver.resolve_many("p1", (B, A)) == {B: "second", A: "first"}
    assert calls["catalog"] == calls["inventory"] == 1
    assert len(calls["approval"]) == 1
    assert calls["approval"][0][-1] == plan.authorization("p1", "SIT")
    assert resolver("p1", A) == "first"  # Original callable contract still works.
    assert calls["catalog"] == calls["inventory"] == len(calls["approval"]) == 2
    assert repr(resolver) == "BoundSecrets(<private>)"
    assert provider.bind_serial("operator", plan, "SIT", 2)("p1", C) == "next-step-only"


@pytest.mark.parametrize(
    "project,refs", [("other", (A,)), ("p1", (C,)), ("p1", (A, C)), ("p1", (A, A)), ("p1", ())]
)
def test_serial_batch_rejects_other_step_or_ambiguous_requests_before_inventory(
    batch, project, refs
):
    provider, plan, _, _, calls, _ = batch
    with pytest.raises(SecretAccessDenied, match="^SECRET_ACCESS_DENIED$"):
        provider.bind_serial("operator", plan, "SIT", 1).resolve_many(project, refs)
    assert calls == {"catalog": 0, "approval": [], "inventory": 0}


@pytest.mark.parametrize("number", [0, -1, 3, True, 1.0, "1"])
def test_serial_batch_requires_exact_bounded_step_number(batch, number):
    provider, plan, *_ = batch
    with pytest.raises(SecretAccessDenied):
        provider.bind_serial("operator", plan, "SIT", number)


@pytest.mark.parametrize(
    "damage", ["identity", "approval", "missing-entry", "missing-file", "rotate"]
)
def test_serial_batch_rereads_current_authority_and_values_without_cached_partial_results(
    batch, damage
):
    provider, plan, path, entries, calls, state = batch
    resolver = provider.bind_serial("operator", plan, "SIT", 1)
    assert resolver.resolve_many("p1", (A, B)) == {A: "first", B: "second"}
    if damage == "identity":
        state["active"] = False
    elif damage == "approval":
        state["decision"] = "execution_not_approved"
    elif damage == "missing-entry":
        path.write_text(json.dumps(entries[1:]))
    elif damage == "missing-file":
        path.unlink()
    else:
        entries[0]["value"] = "rotated-current-value"
        path.write_text(json.dumps(entries))
        assert resolver.resolve_many("p1", (A, B)) == {A: "rotated-current-value", B: "second"}
        assert calls["inventory"] == 2
        return
    with pytest.raises(SecretAccessDenied, match="^SECRET_ACCESS_DENIED$"):
        resolver.resolve_many("p1", (B, A))
