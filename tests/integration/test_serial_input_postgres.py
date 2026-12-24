"""Installed private CLI reads fixed PG rows with only the dataset SELECT role."""

import json
import os
import subprocess
import sys

import pytest
import test_serial_plan_reservation as reservation_tests
from google.protobuf.json_format import MessageToJson
from pts_platform.execution_authorization import ExecutionApproval
from pts_platform.http_spec.draft import HttpRequestDraft
from pts_platform.http_spec.models import checksum
from pts_platform.http_spec.scenarios import SerialHttpScenarioDraft
from pts_platform.leases import LeaseKey, Resources
from pts_platform.leases.plan import (
    SerialDatasetExecutionAdmissionRequest,
    SerialDatasetExecutionPlan,
    SerialDatasetExecutionSelection,
)
from pts_platform.runner_proto import runner_pb2 as wire
from pts_platform.scheduler import reserve_dataset_plan
from test_http_job_e2e import dataset_reader

jobs = reservation_tests.jobs
deployment = reservation_tests.deployment
serial_reservation = reservation_tests.serial_reservation


@pytest.mark.parametrize("random", [False, True])
def test_installed_serial_input_reads_actual_allocated_rows_without_control_access(
    serial_reservation, tmp_path, random
):
    item = serial_reservation
    item["reserve"]()  # Consume rows 0/1, proving nonzero assigned positions.
    saved = item["drafts"].save(
        "p1",
        "row",
        1,
        HttpRequestDraft.model_validate(
            {
                "spec": {
                    "project_id": "p1",
                    "request_id": "row",
                    "path": "/row",
                    "query": [{"name": "account", "value": "fixed"}],
                },
                "config": {"base_url": "https://example.test"},
            }
        ),
    )
    reference = item["drafts"].publish("p1", "row", 1, saved.content_sha256)
    saved = item["scenarios"].save(
        "p1",
        "rows",
        1,
        SerialHttpScenarioDraft.model_validate(
            {
                "mode": "serial",
                "steps": [
                    reference.model_dump(mode="json")
                    | {
                        "data_variables": {"account": "account"},
                        "query_bindings": {"account": "account"},
                    }
                ],
            }
        ),
    )
    config = item["plan"].dataset.model_dump(mode="json")
    if random:
        config["read_policy"].update(order="random", seed=7)
    plan = SerialDatasetExecutionPlan(
        snapshot=item["scenarios"].snapshot("p1", "rows", 1, saved.content_sha256), dataset=config
    )
    item["membership"].replace_execution_approvals(
        "p1", (ExecutionApproval(project_id="p1", **plan.authorization("p1", "SIT").model_dump()),)
    )
    request = SerialDatasetExecutionAdmissionRequest(
        environment="SIT",
        plan=SerialDatasetExecutionSelection(scenario=plan.reference(), dataset=plan.dataset),
    )
    grant = reserve_dataset_plan(
        item["data"],
        item["ledger"],
        "operator",
        request,
        key=LeaseKey(project_id="p1", run_id="rows", shard_id="s", attempt=1),
        node_id="n",
        resources=Resources(
            cpu_millicores=100, memory_bytes=67108864, file_descriptors=10, connections=1
        ),
        ttl_seconds=30,
        rows=3,
    ).lease
    command = wire.RunnerCommand(
        command_id=2,
        notice_type=wire.LEASE_NOTICE_TYPE_RESERVED,
        lease=wire.OpenLease(
            key=wire.LeaseKey(**grant.key.model_dump()), fencing_token=grant.fencing_token
        ),
        dataset_input=wire.DatasetInput(
            ref=wire.DatasetReference(**plan.dataset.dataset_ref.model_dump()),
            start_row=grant.allocation.start_row,
            end_row=grant.allocation.end_row,
            read_policy=wire.DatasetReadPolicy(
                **plan.dataset.read_policy.model_dump(exclude={"seed"})
            ),
        ),
        serial_plan=wire.SerialFormalPlan(
            plan_sha256=checksum(plan.model_dump(mode="json")),
            plan_json=plan.model_dump_json().encode(),
        ),
    )
    command.lease.expires_at.FromDatetime(grant.expires_at)
    if random:
        command.dataset_input.read_policy.seed = "7"
    with dataset_reader(item["dsn"]) as reader:
        env = {key: value for key, value in os.environ.items() if not key.startswith("PTS_")}
        env["PTS_RUNNER_DATASET_DSN"] = reader
        completed = subprocess.run(
            [
                os.getenv("PTS_TEST_RUNTIME_PYTHON", sys.executable),
                "-I",
                "-m",
                "pts_platform.datasets.serial_input",
            ],
            input=MessageToJson(command).encode(),
            capture_output=True,
            env=env,
            cwd=tmp_path,
            timeout=8,
        )
    assert completed.returncode == 0, completed.stderr
    data = json.loads(completed.stdout)
    rows = data["rows"]
    assert [row["row_index"] for row in rows] == [2, 3, 4]
    sources = [row["source_row_index"] for row in rows]
    assert sorted(sources) == [2, 3, 4]
    assert (sources != [2, 3, 4]) == random
    assert [row["data"] for row in rows] == [{"account": "abcdef"[index]} for index in sources]
    assert b"password" not in completed.stdout and completed.stderr == b""
