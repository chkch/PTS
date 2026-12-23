"""Native observations become one immutable v2 batch without payload data."""

import sqlite3
from datetime import UTC, datetime

import pytest
from google.protobuf.json_format import MessageToDict
from pts_platform.http_spec.models import HttpConfig, HttpRequestSpec, Layer, checksum
from pts_platform.http_spec.resolver import resolve_http
from pts_platform.leases.plan import DatasetExecutionPlan
from pts_platform.metrics import aggregate
from pts_platform.native_metrics import NativeMetrics, seal_native_metrics
from pts_platform.runner_proto import runner_pb2 as wire
from pts_platform.runner_spool import RunnerSpool


@pytest.fixture
def envelope():
    ref = {
        "project_id": "p",
        "dataset_id": "data",
        "version": 1,
        "content_sha256": "b" * 64,
        "schema_sha256": "c" * 64,
    }
    snapshot = resolve_http(
        HttpRequestSpec(project_id="p", request_id="r", path="/private-url"),
        (Layer(scope="api", config=HttpConfig(base_url="https://example.test")),),
    )
    plan = DatasetExecutionPlan(snapshot=snapshot, dataset={"dataset_ref": ref})
    command = wire.RunnerCommand(
        command_id=1,
        notice_type=wire.LEASE_NOTICE_TYPE_RESERVED,
        lease=wire.OpenLease(
            key=wire.LeaseKey(project_id="p", run_id="run", shard_id="http", attempt=1),
            fencing_token=1,
        ),
        dataset_input=wire.DatasetInput(
            ref=wire.DatasetReference(**ref),
            start_row=5,
            end_row=7,
            read_policy=wire.DatasetReadPolicy(
                mode="unique", exhaustion="stop_run", order="sequential"
            ),
        ),
        formal_plan=wire.FormalPlan(
            plan_sha256=checksum(plan.model_dump(mode="json")),
            target_origin="https://example.test",
            snapshot_json=snapshot.model_dump_json().encode(),
        ),
    )
    command.lease.expires_at.FromDatetime(datetime(2030, 1, 1, tzinfo=UTC))
    return {
        "command": MessageToDict(command, preserving_proto_field_name=True),
        "samples": [
            {
                "index": i,
                "at": "2026-12-23T00:00:00Z",
                "sent": True,
                "status": "success",
                "duration_us": 1200,
                "bytes_sent": 0,
                "bytes_received": 3,
            }
            for i in (5, 6)
        ],
        "complete": True,
        "finished_at": "2026-12-23T00:00:01Z",
    }


def seal(envelope, tmp_path):
    path = tmp_path / "spool.sqlite"
    spool = RunnerSpool(path)
    return path, spool, seal_native_metrics(NativeMetrics.model_validate(envelope), spool)


def test_complete_batch_is_v2_exact_and_retry_keeps_same_queue_entry(envelope, tmp_path):
    path, spool, batch = seal(envelope, tmp_path)
    totals = aggregate((batch,), expected_producers={("http", 1)})
    assert (totals.scheduled, totals.sent, totals.completed, totals.success, totals.failed) == (
        2,
        2,
        2,
        2,
        0,
    )
    assert totals.duration_count == 2 and totals.bytes_received == 6
    assert totals.histogram_schema == 2 and not totals.incomplete
    assert seal_native_metrics(NativeMetrics.model_validate(envelope), spool) == batch
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT count(*) FROM pending_batches").fetchone() == (1,)
        raw = db.execute("SELECT payload FROM pending_batches").fetchone()[0]
    assert b"private-url" not in raw and b"example.test" not in raw and b"snapshot" not in raw


def test_unsent_denial_is_dropped_and_does_not_fabricate_sent_or_duration(envelope, tmp_path):
    envelope["samples"] = [
        {**envelope["samples"][0], "sent": False, "status": "failed", "bytes_received": 0}
    ]
    envelope["complete"] = False
    _, _, batch = seal(envelope, tmp_path)
    totals = aggregate((batch,))
    assert (
        totals.scheduled,
        totals.sent,
        totals.completed,
        totals.dropped,
        totals.duration_count,
    ) == (1, 0, 0, 1, 0)
    assert totals.incomplete


def test_timeout_records_failed_and_timeout_including_actual_duration(envelope, tmp_path):
    envelope["complete"] = False
    envelope["samples"] = [{**envelope["samples"][0], "status": "timeout", "duration_us": 2000}]
    _, _, batch = seal(envelope, tmp_path)
    totals = aggregate((batch,))
    assert (totals.sent, totals.failed, totals.timeout, totals.duration_sum_us) == (1, 1, 1, 2000)
    assert totals.incomplete


@pytest.mark.parametrize(
    "damage",
    [
        "duplicate-row",
        "foreign-row",
        "missing-row",
        "unsent-success",
        "wrong-project",
        "plan-digest",
        "future",
        "non-utc",
        "overflow",
        "extra-field",
    ],
)
def test_invalid_or_foreign_observations_do_not_enter_queue(envelope, tmp_path, damage):
    if damage == "duplicate-row":
        envelope["samples"][1]["index"] = 5
    elif damage == "foreign-row":
        envelope["samples"][1]["index"] = 7
    elif damage == "missing-row":
        envelope["samples"].pop()
    elif damage == "unsent-success":
        envelope["samples"][0]["sent"] = False
    elif damage == "wrong-project":
        envelope["command"]["lease"]["key"]["project_id"] = "other"
    elif damage == "plan-digest":
        envelope["command"]["formal_plan"]["plan_sha256"] = "0" * 64
    elif damage == "future":
        envelope["samples"][0]["at"] = "2026-12-24T00:00:00Z"
    elif damage == "non-utc":
        envelope["finished_at"] = "2026-12-23T00:00:01+01:00"
    elif damage == "overflow":
        envelope["samples"][0]["duration_us"] = -1
    else:
        envelope["samples"][0]["response_body"] = "private-body"
    path = tmp_path / "spool.sqlite"
    spool = RunnerSpool(path)
    with pytest.raises(ValueError):
        seal_native_metrics(NativeMetrics.model_validate(envelope), spool)
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT count(*) FROM pending_batches").fetchone() == (0,)


def test_cli_error_does_not_echo_corrupted_input(tmp_path):
    import subprocess
    import sys

    response = subprocess.run(
        [
            sys.executable,
            "-m",
            "pts_platform.native_metrics",
            "--spool",
            str(tmp_path / "spool.sqlite"),
        ],
        input='{"private-marker":"value","private-marker":"other"}',
        text=True,
        capture_output=True,
        timeout=5,
    )
    assert response.returncode == 2
    assert response.stdout == "" and response.stderr == "NATIVE_METRICS_INVALID\n"


def test_empty_aborted_workload_is_incomplete_and_fabricates_no_samples(envelope, tmp_path):
    envelope["samples"] = []
    envelope["complete"] = False
    _, _, batch = seal(envelope, tmp_path)
    totals = aggregate((batch,))
    assert totals.incomplete
    assert totals.sent == totals.completed == totals.duration_count == 0
