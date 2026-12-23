"""An ACK, missing producer, incomplete sample set or missing stop never passes."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from pts_platform.job_results import judge_http_result
from pts_platform.metrics import aggregate
from pts_platform.metrics.recorder import Recorder


def complete_metrics():
    recorder = Recorder(project_id="p", run_id="r", workload_id="http", shard_id="http", attempt=1)
    now = datetime(2026, 12, 23, tzinfo=UTC)
    for _ in range(2):
        recorder.record_scheduled(now, "request")
        recorder.record_sent(now, "request")
        recorder.record_completed(now, "request", "success", 1234)
    return aggregate(
        (recorder.flush_before(now + timedelta(seconds=1)),), expected_producers={("http", 1)}
    )


@pytest.mark.parametrize(
    "status,elapsed,exhausted,rows,changes,result",
    [
        ("stopped", False, True, 2, {}, "PASS"),
        ("active", False, True, 2, {}, "PENDING"),
        ("active", True, True, 2, {}, "INCONCLUSIVE"),
        ("expired", True, True, 2, {}, "INCONCLUSIVE"),
        ("stopped", False, False, 2, {}, "INCONCLUSIVE"),
        ("stopped", False, True, 2, {"incomplete": True}, "INCONCLUSIVE"),
        ("stopped", False, True, 2, {"sent": 1}, "INCONCLUSIVE"),
        ("stopped", False, True, 2, {"scheduled": 3}, "INCONCLUSIVE"),
        ("stopped", False, True, 2, {"duration_count": 1}, "INCONCLUSIVE"),
        ("stopped", False, True, 2, {"histogram_schema": 1}, "INCONCLUSIVE"),
        ("stopped", False, True, 2, {"failed": 1, "success": 1}, "FAIL"),
        ("stopped", False, False, 2, {"failed": 1, "incomplete": True}, "FAIL"),
        ("stopped", False, True, 2, {"dropped": 1}, "FAIL"),
        ("stopped", False, True, 0, {}, "INCONCLUSIVE"),
        ("stopped", False, True, 21, {}, "INCONCLUSIVE"),
    ],
)
def test_execution_result_requires_all_completion_evidence(
    status, elapsed, exhausted, rows, changes, result
):
    actual, _ = judge_http_result(
        status=status,
        elapsed=elapsed,
        exhausted=exhausted,
        expected_rows=rows,
        metrics=replace(complete_metrics(), **changes),
    )
    assert actual == result
