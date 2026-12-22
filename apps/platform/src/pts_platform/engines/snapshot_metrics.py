"""Normalize bounded native-engine request samples into the shared metric contract."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from pts_platform.http_spec.models import strict_json
from pts_platform.metrics import MetricBatch, Recorder
from pts_platform.metrics.contract import frozen_thresholds
from pts_platform.runner_spool import RunnerSpool

METRIC_FILE = "telemetry.jsonl"
_MAX_METRIC_BYTES = 512 * 1024


@dataclass(frozen=True)
class SnapshotTelemetry:
    spool: RunnerSpool
    workload_id: str
    shard_id: str
    attempt: int
    operation: str
    # The run's frozen SLO threshold list, in microseconds and in its frozen order.
    slo_thresholds_us: tuple[int, ...] = ()

    def __post_init__(self):
        # A frozen dataclass alone leaves caller-owned lists mutable until run_batch.
        # Recorder validates the whole tuple again before any engine can start.
        if not isinstance(self.slo_thresholds_us, tuple):
            object.__setattr__(self, "slo_thresholds_us", frozen_thresholds(self.slo_thresholds_us))


def collect_engine_metrics(
    path: Path,
    recorder: Recorder,
    operation: str,
    *,
    expected_count: int,
    expected_failures: int | None,
) -> MetricBatch:
    incomplete = False
    try:
        with path.open("rb") as samples:
            raw = samples.read(_MAX_METRIC_BYTES + 1)
    except OSError:
        raw = b""
        incomplete = True
    incomplete |= len(raw) > _MAX_METRIC_BYTES

    started = completed = failed = 0
    observed = datetime.now(UTC)
    latest = None
    for line in raw[:_MAX_METRIC_BYTES].splitlines():
        try:
            point = strict_json(line.decode("utf-8"))
            if point["type"] != "Point":
                continue
            metric = point["metric"]
            if metric not in ("pts_http_start", "pts_http_complete"):
                continue
            data = point["data"]
            timestamp = datetime.fromisoformat(data["time"])
            if timestamp.utcoffset() is None:
                raise ValueError("METRIC_TIME_INVALID")
            at = timestamp.astimezone(UTC)
            if at > observed:
                raise ValueError("METRIC_TIME_INVALID")
            if metric == "pts_http_start":
                if type(data["value"]) is not int or data["value"] != 1:
                    raise ValueError("METRIC_START_INVALID")
                if started == expected_count:
                    raise ValueError("METRIC_COUNT_INVALID")
                recorder.record_scheduled(at, operation)
                recorder.record_sent(at, operation)
                started += 1
            else:
                if completed == expected_count:
                    raise ValueError("METRIC_COUNT_INVALID")
                duration = data["value"]
                status = data["tags"]["outcome"]
                recorder.record_completed(at, operation, status, duration)
                completed += 1
                failed += status != "success"
            latest = at if latest is None else max(latest, at)
        except (KeyError, TypeError, ValueError, OverflowError, RecursionError):
            incomplete = True

    if (
        incomplete
        or started != expected_count
        or completed != expected_count
        or failed != expected_failures
    ):
        recorder.mark_incomplete()
    return recorder.flush_before((latest or observed).replace(microsecond=0) + timedelta(seconds=1))
