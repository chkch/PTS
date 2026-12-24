"""Full serial approvals bind both fixed scenario and parameter inputs."""

import json
import subprocess
import sys

import pytest
import test_serial_runtime as runtime_tests
from pts_platform.http_spec.models import canonical, checksum
from pts_platform.http_spec.runtime import PreparationError
from pts_platform.leases.models import LeaseError
from pts_platform.leases.plan import (
    DatasetExecutionPlan,
    PublishedDatasetExecutionPlan,
    SerialDatasetExecutionAdmission,
    SerialDatasetExecutionPlan,
    SerialDatasetExecutionSelection,
)
from pts_platform.serial_runtime import SerialTransaction
from pydantic import ValidationError

serial_snapshot = runtime_tests.serial_snapshot


def dataset():
    return {
        "dataset_ref": {
            "project_id": "p1",
            "dataset_id": "data",
            "version": 1,
            "content_sha256": "a" * 64,
            "schema_sha256": "b" * 64,
        }
    }


@pytest.mark.parametrize("change", ["dataset", "version", "content", "schema", "exhaustion"])
def test_complete_plan_approval_changes_for_every_parameter_binding(serial_snapshot, change):
    frozen = serial_snapshot()
    plan = SerialDatasetExecutionPlan(snapshot=frozen, dataset=dataset())
    altered = plan.dataset.model_dump(mode="json")
    field = {
        "dataset": "dataset_id",
        "version": "version",
        "content": "content_sha256",
        "schema": "schema_sha256",
    }.get(change)
    if change == "exhaustion":
        altered["read_policy"]["exhaustion"] = "stop_chain"
    else:
        altered["dataset_ref"][field] = (
            2 if change == "version" else "c" * 64 if change in ("content", "schema") else "other"
        )
    other = SerialDatasetExecutionPlan(snapshot=frozen, dataset=altered)
    assert (
        plan.authorization("p1", "SIT").plan_sha256 != other.authorization("p1", "SIT").plan_sha256
    )
    assert plan.authorization("p1", "SIT").plan_sha256 != checksum(frozen.model_dump(mode="json"))
    assert (
        SerialTransaction.from_plan(plan).prepare().plan_sha256
        == plan.authorization("p1", "SIT").plan_sha256
    )


def test_serial_plan_roundtrip_and_selection_reference_are_exact(serial_snapshot):
    plan = SerialDatasetExecutionPlan(snapshot=serial_snapshot(), dataset=dataset())
    assert SerialDatasetExecutionPlan.model_validate_json(plan.model_dump_json()) == plan
    selection = SerialDatasetExecutionSelection(scenario=plan.reference(), dataset=plan.dataset)
    assert selection.kind == "serial" and selection.scenario.snapshot_digest == plan.snapshot.digest
    auth = plan.authorization("p1", "SIT")
    assert auth.target_origins == ("https://example.test",)
    assert auth.plan_sha256 == checksum(plan.model_dump(mode="json"))
    with pytest.raises(LeaseError, match="PERMISSION_DENIED"):
        plan.authorization("other", "SIT")


@pytest.mark.parametrize("scope", ["plan", "selection"])
def test_serial_inputs_cannot_mix_projects(serial_snapshot, scope):
    config = dataset()
    config["dataset_ref"]["project_id"] = "other"
    frozen = serial_snapshot()
    with pytest.raises(ValidationError, match="one project"):
        if scope == "plan":
            SerialDatasetExecutionPlan(snapshot=frozen, dataset=config)
        else:
            reference = SerialDatasetExecutionPlan(snapshot=frozen, dataset=dataset()).reference()
            SerialDatasetExecutionSelection(scenario=reference, dataset=config)


@pytest.mark.parametrize("model", [DatasetExecutionPlan, PublishedDatasetExecutionPlan])
def test_legacy_single_snapshot_models_do_not_accept_serial_plan(serial_snapshot, model):
    plan = SerialDatasetExecutionPlan(snapshot=serial_snapshot(), dataset=dataset())
    with pytest.raises(ValidationError):
        model.model_validate(plan.model_dump(mode="json"))


def test_selection_rejects_caller_snapshot_and_non_unique_input(serial_snapshot):
    plan = SerialDatasetExecutionPlan(snapshot=serial_snapshot(), dataset=dataset())
    selection = SerialDatasetExecutionSelection(
        scenario=plan.reference(), dataset=plan.dataset
    ).model_dump(mode="json")
    with pytest.raises(ValidationError):
        SerialDatasetExecutionSelection.model_validate(
            selection | {"snapshot": plan.snapshot.model_dump(mode="json")}
        )
    config = dataset() | {"read_policy": {"mode": "reusable"}}
    with pytest.raises(ValidationError):
        SerialDatasetExecutionPlan(snapshot=plan.snapshot, dataset=config)


def test_full_plan_cannot_hide_external_mutation_from_runtime_binding(serial_snapshot):
    plan = SerialDatasetExecutionPlan(snapshot=serial_snapshot(), dataset=dataset())
    runtime = SerialTransaction.from_plan(plan)
    expected = runtime.plan_sha256
    plan.snapshot.payload.steps[0].extract.clear()
    assert runtime.prepare().plan_sha256 == expected
    with pytest.raises(PreparationError, match="SERIAL_RUNTIME_PLAN_INVALID"):
        SerialTransaction.from_plan(plan)


def test_private_runtime_accepts_only_valid_full_plan_and_emits_its_complete_digest(
    serial_snapshot, tmp_path
):
    plan = SerialDatasetExecutionPlan(snapshot=serial_snapshot(), dataset=dataset())
    frames = (
        canonical(plan.model_dump(mode="json")) + "\n" + canonical({"operation": "prepare"}) + "\n"
    )
    result = subprocess.run(
        [sys.executable, "-I", "-m", "pts_platform.serial_runtime"],
        input=frames,
        capture_output=True,
        text=True,
        cwd=tmp_path,
        timeout=5,
    )
    assert result.returncode == 0 and result.stderr == ""
    step = json.loads(result.stdout.splitlines()[-1])["step"]
    assert step["plan_sha256"] == plan.authorization("p1", "SIT").plan_sha256
    assert SerialDatasetExecutionAdmission(environment="SIT", plan=plan).plan == plan
