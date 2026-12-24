"""Public fixed declarations and PG admission agree on pinned parameter schema columns."""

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


@pytest.mark.parametrize("column", ["account", "absent", "Account"])
def test_public_data_declaration_is_fixed_and_pg_rejects_unknown_pinned_columns(
    serial_reservation, column
):
    item = serial_reservation
    draft = HttpRequestDraft.model_validate(
        {
            "spec": {
                "project_id": "p1",
                "request_id": "row",
                "path": "/row",
                "query": [{"name": "account", "value": "fixed"}],
            },
            "config": {"base_url": "https://example.test"},
        }
    )
    saved = item["drafts"].save("p1", "row", 1, draft)
    reference = item["drafts"].publish("p1", "row", 1, saved.content_sha256).model_dump(mode="json")
    url = "/api/v1/projects/p1/http-scenario-drafts/data-chain/versions/1"
    response = item["api"].put(
        url,
        headers=bearer(item["tokens"], "editor"),
        json={
            "mode": "serial",
            "steps": [
                reference
                | {"data_variables": {"account": column}, "query_bindings": {"account": "account"}}
            ],
        },
    )
    assert response.status_code == 200, response.text
    snapshot_response = item["api"].get(
        url + "/snapshot",
        headers=bearer(item["tokens"], "editor"),
        params={"content_sha256": response.json()["content_sha256"]},
    )
    assert snapshot_response.status_code == 200, snapshot_response.text
    snapshot = SerialHttpScenarioSnapshot.model_validate(snapshot_response.json())
    assert snapshot.payload.steps[0].data_variables == {"account": column}
    plan = SerialDatasetExecutionPlan(snapshot=snapshot, dataset=item["plan"].dataset)
    item["membership"].replace_execution_approvals(
        "p1", (ExecutionApproval(project_id="p1", **plan.authorization("p1", "SIT").model_dump()),)
    )
    request = SerialDatasetExecutionAdmissionRequest(
        environment="SIT",
        plan=SerialDatasetExecutionSelection(dataset=plan.dataset, scenario=plan.reference()),
    )
    if column == "account":
        item["reserve"](request)
        assert reservation_tests.counts(item["dsn"]) == (1, 1, 1, 1)
        assert item["ledger"].deliver_runner_command() == "delivered"
        (staged,) = item["ledger"].list_staged_serial_commands("n")
        assert staged.submission.plan == plan
    else:
        with pytest.raises(LeaseError, match="EXECUTION_PLAN_INVALID"):
            item["reserve"](request)
        assert reservation_tests.counts(item["dsn"]) == (0, 0, 0, 0)
