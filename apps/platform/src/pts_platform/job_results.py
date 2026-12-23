"""Execution completion evidence; performance/SLO gates are a separate contract."""

from pts_platform.metrics.summary import Aggregate


def judge_http_result(
    *, status: str, elapsed: bool, exhausted: bool, expected_rows: int, metrics: Aggregate
) -> tuple[str, str]:
    if status == "active":
        return ("INCONCLUSIVE", "STOP_UNCONFIRMED") if elapsed else ("PENDING", "RUN_ACTIVE")
    if status != "stopped":
        return "INCONCLUSIVE", "EXECUTION_NOT_COMPLETED"
    if metrics.failed or metrics.timeout or metrics.dropped:
        return "FAIL", "REQUEST_FAILED"
    if not exhausted:
        return "INCONCLUSIVE", "EXECUTION_NOT_COMPLETED"
    if metrics.incomplete:
        return "INCONCLUSIVE", "METRICS_INCOMPLETE"
    if metrics.histogram_schema != 2:
        return "INCONCLUSIVE", "METRICS_SCHEMA_MISMATCH"
    if not 1 <= expected_rows <= 20 or any(
        count != expected_rows
        for count in (
            metrics.scheduled,
            metrics.sent,
            metrics.completed,
            metrics.success,
            metrics.duration_count,
        )
    ):
        return "INCONCLUSIVE", "METRICS_COUNT_MISMATCH"
    return "PASS", "EXECUTION_COMPLETE"
