"""Public serial bearer declarations stay fixed and use the pinned column type."""

import json

import psycopg
import pytest
import test_serial_plan_reservation as reservation_tests
from pts_platform.execution_authorization import ExecutionApproval
from pts_platform.http_spec.draft import HttpRequestDraft
from pts_platform.http_spec.scenarios import SerialHttpScenarioSnapshot
from pts_platform.leases.models import LeaseError
from pts_platform.leases.plan import (
    SerialDatasetExecutionAdmissionRequest,
    SerialDatasetExecutionPlan,
    SerialDatasetExecutionSelection,
)
from test_runtime_access import bearer

jobs = reservation_tests.jobs
deployment = reservation_tests.deployment
serial_reservation = reservation_tests.serial_reservation


@pytest.mark.parametrize("kind", ["string", "integer"])
def test_public_data_bearer_binding_is_fixed_and_requires_pinned_string_column(
    serial_reservation, kind
):
    item = serial_reservation
    dataset = item["api"].put(
        "/api/v1/projects/p1/datasets/credential/versions/1",
        headers=bearer(item["tokens"], "editor")
        | {
            "Content-Type": "text/csv",
            "X-Dataset-Columns": json.dumps([{"name": "credential", "kind": kind}]),
        },
        content=b"credential\nopaque.row.a\nopaque.row.b\n"
        if kind == "string"
        else b"credential\n42\n43\n",
    )
    assert dataset.status_code == 200, dataset.text
    step = item["body"]["plan"]["publication"] | {
        "data_variables": {"auth": "credential"},
        "runtime_bearer_parameter": "auth",
    }
    url = "/api/v1/projects/p1/http-scenario-drafts/data-bearer/versions/1"
    saved = item["api"].put(
        url, headers=bearer(item["tokens"], "editor"), json={"mode": "serial", "steps": [step]}
    )
    assert saved.status_code == 200, saved.text
    read = item["api"].get(
        url + "/snapshot",
        headers=bearer(item["tokens"], "editor"),
        params={"content_sha256": saved.json()["content_sha256"]},
    )
    assert read.status_code == 200, read.text
    snapshot = SerialHttpScenarioSnapshot.model_validate(read.json())
    assert snapshot.payload.steps[0].runtime_bearer_parameter == "auth"
    assert "opaque.row" not in read.text
    plan = SerialDatasetExecutionPlan(
        snapshot=snapshot, dataset={"dataset_ref": dataset.json()["ref"]}
    )
    item["membership"].replace_execution_approvals(
        "p1", (ExecutionApproval(project_id="p1", **plan.authorization("p1", "SIT").model_dump()),)
    )
    request = SerialDatasetExecutionAdmissionRequest(
        environment="SIT",
        plan=SerialDatasetExecutionSelection(dataset=plan.dataset, scenario=plan.reference()),
    )
    if kind == "string":
        item["reserve"](request)
        assert reservation_tests.counts(item["dsn"]) == (1, 1, 1, 1)
    else:
        with pytest.raises(LeaseError, match="EXECUTION_PLAN_INVALID"):
            item["reserve"](request)
        assert reservation_tests.counts(item["dsn"]) == (0, 0, 0, 0)


def test_public_bearer_binding_rejects_existing_static_authorization_without_saving(
    serial_reservation,
):
    item = serial_reservation
    draft = HttpRequestDraft.model_validate(
        {
            "spec": {"project_id": "p1", "request_id": "auth-ref", "path": "/auth"},
            "config": {
                "base_url": "https://example.test",
                "headers": [
                    {"name": "Authorization", "value": {"secret_id": "existing", "version": 1}}
                ],
            },
        }
    )
    saved = item["drafts"].save("p1", "auth-ref", 1, draft)
    reference = (
        item["drafts"].publish("p1", "auth-ref", 1, saved.content_sha256).model_dump(mode="json")
    )
    response = item["api"].put(
        "/api/v1/projects/p1/http-scenario-drafts/conflict/versions/1",
        headers=bearer(item["tokens"], "editor"),
        json={
            "mode": "serial",
            "steps": [
                reference
                | {"data_variables": {"auth": "account"}, "runtime_bearer_parameter": "auth"}
            ],
        },
    )
    assert response.status_code == 422
    assert "existing" not in response.text
    with psycopg.connect(item["dsn"]) as db:
        assert db.execute(
            "SELECT count(*) FROM http_scenario_draft_versions WHERE scenario_id='conflict'"
        ).fetchone() == (0,)
    assert reservation_tests.counts(item["dsn"]) == (0, 0, 0, 0)
