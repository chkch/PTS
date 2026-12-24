"""Serial completion tolerates failed-row skips while preserving exact numeric coverage."""

import sqlite3
from datetime import UTC, datetime, timedelta

import pytest
import test_serial_input as input_tests
from google.protobuf.json_format import MessageToDict
from pts_platform.metrics import aggregate
from pts_platform.runner_spool import RunnerSpool
from pts_platform.serial_metrics import SerialMetrics, seal_serial_metrics

serial_input = input_tests.serial_input
data_plan = input_tests.data_plan


@pytest.fixture
def serial_envelope(serial_input):
    _, _, command = serial_input
    finished = datetime.now(UTC)
    return {
        "command": MessageToDict(command(), preserving_proto_field_name=True),
        "samples": [
            {
                "index": i,
                "at": (finished - timedelta(milliseconds=10)).isoformat(),
                "sent": True,
                "status": "success",
                "duration_us": 1000,
                "bytes_sent": 0,
                "bytes_received": 3,
            }
            for i in range(8)
        ],
        "summary": {"transactions": 4, "failed_transactions": 0, "steps": 8},
        "complete": True,
        "finished_at": finished.isoformat(),
    }


def seal(envelope, tmp_path):
    path = tmp_path / "spool.sqlite"
    spool = RunnerSpool(path)
    batch = seal_serial_metrics(SerialMetrics.model_validate(envelope), spool)
    return path, spool, batch, aggregate((batch,))


def test_serial_numeric_v2_batch_is_idempotent_without_runtime_values(serial_envelope, tmp_path):
    path, spool, batch, totals = seal(serial_envelope, tmp_path)
    assert batch.workload_id == "http-serial" and not batch.incomplete
    assert (totals.scheduled, totals.sent, totals.completed, totals.success, totals.failed) == (
        8,
        8,
        8,
        8,
        0,
    )
    assert seal_serial_metrics(SerialMetrics.model_validate(serial_envelope), spool) == batch
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT count(*) FROM pending_batches").fetchone() == (1,)
        raw = db.execute("SELECT payload FROM pending_batches").fetchone()[0]
    assert all(
        value not in raw
        for value in (b"example.test", b"account", b"snapshot", b"token", b"plan_sha256")
    )


def test_failed_transaction_skips_remaining_steps_without_inventing_samples(
    serial_envelope, tmp_path
):
    serial_envelope["samples"][0]["status"] = "failed"
    del serial_envelope["samples"][1]
    serial_envelope["summary"].update(failed_transactions=1, steps=7)
    _, _, batch, totals = seal(serial_envelope, tmp_path)
    assert not batch.incomplete
    assert (totals.scheduled, totals.success, totals.failed) == (7, 6, 1)


def test_partial_or_unsent_observations_remain_incomplete(serial_envelope, tmp_path):
    serial_envelope.update(complete=False, summary=None)
    serial_envelope["samples"] = [
        serial_envelope["samples"][0] | {"sent": False, "status": "failed", "bytes_received": 0}
    ]
    _, _, batch, totals = seal(serial_envelope, tmp_path)
    assert batch.incomplete
    assert (totals.scheduled, totals.sent, totals.completed, totals.dropped) == (1, 0, 0, 1)


@pytest.mark.parametrize(
    "mode",
    [
        "duplicate",
        "gap",
        "after-failure",
        "row-skip",
        "too-many",
        "missing-summary",
        "transactions",
        "failures",
        "steps",
        "missing-last",
        "future",
        "ancient",
        "digest",
        "policy",
    ],
)
def test_serial_scope_or_completion_mismatch_cannot_enqueue_a_batch(
    serial_envelope, tmp_path, mode
):
    envelope = serial_envelope
    if mode == "duplicate":
        envelope["samples"][1]["index"] = 0
    elif mode == "gap":
        del envelope["samples"][0]
    elif mode == "after-failure":
        envelope["samples"][0]["status"] = "failed"
    elif mode == "row-skip":
        del envelope["samples"][2:4]
    elif mode == "too-many":
        envelope["samples"].append(envelope["samples"][-1] | {"index": 8})
    elif mode == "missing-summary":
        envelope["summary"] = None
    elif mode == "transactions":
        envelope["summary"]["transactions"] = 3
    elif mode == "failures":
        envelope["summary"]["failed_transactions"] = 1
    elif mode == "steps":
        envelope["summary"]["steps"] = 7
    elif mode == "missing-last":
        envelope["samples"].pop()
    elif mode == "future":
        envelope["samples"][0]["at"] = (datetime.now(UTC) + timedelta(seconds=1)).isoformat()
    elif mode == "ancient":
        envelope["samples"][0]["at"] = (datetime.now(UTC) - timedelta(seconds=121)).isoformat()
    elif mode == "digest":
        envelope["command"]["serial_plan"]["plan_sha256"] = "0" * 64
    elif mode == "policy":
        envelope["command"]["dataset_input"]["read_policy"]["order"] = "random"
    path = tmp_path / "refused.sqlite"
    spool = RunnerSpool(path)
    with pytest.raises(ValueError):
        seal_serial_metrics(SerialMetrics.model_validate(envelope), spool)
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT count(*) FROM pending_batches").fetchone() == (0,)


def test_metrics_can_seal_after_traffic_lease_has_expired(serial_envelope, tmp_path):
    finished = datetime.fromisoformat(serial_envelope["finished_at"])
    serial_envelope["command"]["lease"]["expires_at"] = (
        finished - timedelta(milliseconds=5)
    ).isoformat()
    _, _, batch, totals = seal(serial_envelope, tmp_path)
    assert not batch.incomplete and totals.success == 8
