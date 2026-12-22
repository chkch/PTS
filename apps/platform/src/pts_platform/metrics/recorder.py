"""Bounded local metric windows. No sample logs or response content."""

import threading
from datetime import UTC, datetime, timedelta

from .contract import (
    BUCKET_COUNTS,
    MAX_UINT64,
    MetricBatch,
    MetricPoint,
    bucket_index,
    frozen_thresholds,
    utc_second,
)

COUNTERS = (
    "scheduled",
    "sent",
    "completed",
    "success",
    "failed",
    "timeout",
    "dropped",
    "duration_sum_us",
    "duration_count",
    "bytes_sent",
    "bytes_received",
)
HISTOGRAM_SCHEMA = 2


class Recorder:
    def __init__(
        self,
        *,
        project_id,
        run_id,
        workload_id,
        shard_id,
        attempt,
        slo_thresholds_us=(),
    ):
        """`slo_thresholds_us` is the run's frozen SLO threshold list, kept in its order."""
        self._slo_thresholds_us = frozen_thresholds(slo_thresholds_us)
        # Reuse the public contract's strict context validation.
        MetricBatch(
            project_id=project_id,
            run_id=run_id,
            workload_id=workload_id,
            shard_id=shard_id,
            attempt=attempt,
            sequence=1,
            watermark=datetime(1970, 1, 1, tzinfo=UTC),
        )
        self._identity = dict(
            project_id=project_id,
            run_id=run_id,
            workload_id=workload_id,
            shard_id=shard_id,
            attempt=attempt,
        )
        self._lock = threading.Lock()
        self._windows = {}
        self._cutoff = None
        self._sequence = 0
        self._incomplete = False

    def mark_incomplete(self):
        """Declare upstream metric loss without fabricating missing counts."""
        with self._lock:
            self._incomplete = True

    def _window(self, at, operation, protocol, metric_kind, status_class):
        if not hasattr(at, "utcoffset") or at.utcoffset() != timedelta(0):
            raise ValueError("METRIC_TIME_INVALID")
        second = at.replace(microsecond=0)
        if self._cutoff is not None and second < self._cutoff:
            self._incomplete = True
            raise ValueError("LATE_METRIC")
        key = (second, operation, protocol, metric_kind, status_class)
        if not all(isinstance(value, str) for value in key[1:4]):
            raise ValueError("METRIC_DIMENSION_INVALID")
        if key not in self._windows:
            # Validate each new window before its first mutation. The exact same dimensions
            # recur on every event within a second, including both scheduled and sent.
            MetricPoint(ts=second, operation=operation, protocol=protocol, metric_kind=metric_kind)
            if len(self._windows) >= 120:
                self._incomplete = True
                raise ValueError("METRIC_BUFFER_FULL")
            self._windows[key] = {
                "bucket_counts": [0] * BUCKET_COUNTS[HISTOGRAM_SCHEMA],
                "slo_counts": [0] * len(self._slo_thresholds_us),
                **{name: 0 for name in COUNTERS},
            }
        return self._windows[key]

    def _flow(self, counter, at, operation, protocol, metric_kind, count=1):
        if type(count) is not int or not 1 <= count <= MAX_UINT64:
            raise ValueError("METRIC_COUNT_INVALID")
        with self._lock:
            row = self._window(at, operation, protocol, metric_kind, "all")
            if row[counter] > MAX_UINT64 - count:
                self._incomplete = True
                raise ValueError("METRIC_COUNTER_OVERFLOW")
            row[counter] += count

    def record_scheduled(self, at, operation, protocol="http", metric_kind="request", *, count=1):
        self._flow("scheduled", at, operation, protocol, metric_kind, count)

    def record_sent(self, at, operation, protocol="http", metric_kind="request"):
        self._flow("sent", at, operation, protocol, metric_kind)

    def record_dropped(self, at, operation, protocol="http", metric_kind="request", *, count=1):
        self._flow("dropped", at, operation, protocol, metric_kind, count)

    def record_completed(
        self,
        at,
        operation,
        status,
        duration_us,
        bytes_sent=0,
        bytes_received=0,
        protocol="http",
        metric_kind="request",
        *,
        count=1,
    ):
        """Record one or more identical events. Durations and byte counts are per event."""
        if type(count) is not int or not 1 <= count <= MAX_UINT64:
            raise ValueError("METRIC_COUNT_INVALID")
        index = bucket_index(duration_us, HISTOGRAM_SCHEMA)
        if any(
            type(value) is not int or not 0 <= value <= MAX_UINT64
            for value in (bytes_sent, bytes_received)
        ):
            raise ValueError("METRIC_BYTES_INVALID")
        if status not in {"success", "failed", "timeout"}:
            raise ValueError("METRIC_STATUS_INVALID")
        # Reject an impossible first update before a zero-completion window is created.
        if max(duration_us, bytes_sent, bytes_received) > MAX_UINT64 // count:
            self.mark_incomplete()
            raise ValueError("METRIC_COUNTER_OVERFLOW")
        met_thresholds = [
            i for i, threshold in enumerate(self._slo_thresholds_us) if duration_us <= threshold
        ]
        with self._lock:
            row = self._window(at, operation, protocol, metric_kind, status)
            increases = {
                "completed": count,
                "success" if status == "success" else "failed": count,
                "duration_sum_us": duration_us * count,
                "duration_count": count,
                "bytes_sent": bytes_sent * count,
                "bytes_received": bytes_received * count,
            }
            if status == "timeout":
                increases["timeout"] = count
            if any(row[key] > MAX_UINT64 - value for key, value in increases.items()):
                self._incomplete = True
                raise ValueError("METRIC_COUNTER_OVERFLOW")
            # Individual bucket and SLO counts are bounded by the validated duration_count.
            for key, value in increases.items():
                row[key] += value
            row["bucket_counts"][index] += count
            for i in met_thresholds:
                row["slo_counts"][i] += count

    def flush_before(self, cutoff):
        utc_second(cutoff)
        with self._lock:
            if self._cutoff is not None and cutoff <= self._cutoff:
                raise ValueError("METRIC_CUTOFF_INVALID")
            keys = sorted(key for key in self._windows if key[0] < cutoff)
            points = []
            for key in keys:
                row = self._windows[key]
                points.append(
                    MetricPoint(
                        ts=key[0],
                        operation=key[1],
                        protocol=key[2],
                        metric_kind=key[3],
                        status_class=key[4],
                        histogram_schema=HISTOGRAM_SCHEMA,
                        bucket_counts=tuple(row["bucket_counts"]),
                        slo_counts=tuple(row["slo_counts"]),
                        **{name: row[name] for name in COUNTERS},
                    )
                )
            batch = MetricBatch(
                **self._identity,
                sequence=self._sequence + 1,
                watermark=cutoff - timedelta(seconds=1),
                incomplete=self._incomplete,
                points=tuple(points),
                slo_thresholds_us=self._slo_thresholds_us,
            )
            for key in keys:
                del self._windows[key]
            self._sequence += 1
            self._cutoff = cutoff
            self._incomplete = False
            return batch
