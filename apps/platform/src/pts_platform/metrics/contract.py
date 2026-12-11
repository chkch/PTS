"""Immutable, strict one-second metric schema; no raw URLs or request values."""

import bisect
from datetime import datetime, timedelta
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, model_validator

BUCKET_UPPERS_US = (
    0,
    100,
    250,
    500,
    1000,
    2000,
    5000,
    10000,
    20000,
    30000,
    50000,
    75000,
    100000,
    150000,
    200000,
    300000,
    500000,
    1000000,
    2000000,
    5000000,
    10000000,
)
BUCKET_COUNT = len(BUCKET_UPPERS_US) + 1
MAX_UINT64 = (1 << 64) - 1
UInt = Annotated[StrictInt, Field(ge=0, le=MAX_UINT64)]
Sequence = Annotated[StrictInt, Field(gt=0, le=MAX_UINT64)]
Attempt = Annotated[StrictInt, Field(gt=0, le=(1 << 32) - 1)]
ID = Annotated[StrictStr, Field(min_length=1, max_length=128, pattern=r"^\S+$")]
Operation = Annotated[StrictStr, Field(pattern=r"^[A-Za-z][A-Za-z0-9_.-]{0,63}$")]
Protocol = Literal["http", "ws", "grpc", "kafka"]
MetricKind = Literal["request", "transaction", "message"]
StatusClass = Literal["all", "success", "failed", "timeout"]


def bucket_index(duration_us: int) -> int:
    if type(duration_us) is not int or not 0 <= duration_us <= MAX_UINT64:
        raise ValueError("DURATION_INVALID")
    return bisect.bisect_left(BUCKET_UPPERS_US, duration_us)


def utc_second(value):
    if (
        not hasattr(value, "utcoffset")
        or value.utcoffset() != timedelta(0)
        or value.microsecond != 0
    ):
        raise ValueError("METRIC_TIME_INVALID")
    return value


class Contract(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, validate_default=True, hide_input_in_errors=True
    )


class MetricPoint(Contract):
    ts: Annotated[datetime, Field(strict=True)]
    operation: Operation
    protocol: Protocol = "http"
    metric_kind: MetricKind = "request"
    status_class: StatusClass = "all"
    histogram_schema: Literal[1] = 1
    bucket_counts: tuple[UInt, ...] = (0,) * BUCKET_COUNT
    scheduled: UInt = 0
    sent: UInt = 0
    completed: UInt = 0
    success: UInt = 0
    failed: UInt = 0
    timeout: UInt = 0
    dropped: UInt = 0
    duration_sum_us: UInt = 0
    duration_count: UInt = 0
    bytes_sent: UInt = 0
    bytes_received: UInt = 0

    @model_validator(mode="after")
    def coherent(self) -> Self:
        utc_second(self.ts)
        if (
            len(self.bucket_counts) != BUCKET_COUNT
            or sum(self.bucket_counts) != self.duration_count
        ):
            raise ValueError("METRIC_BUCKET_INVALID")
        if self.status_class == "all":
            if any(
                (
                    self.completed,
                    self.success,
                    self.failed,
                    self.timeout,
                    self.duration_sum_us,
                    self.duration_count,
                    self.bytes_sent,
                    self.bytes_received,
                )
            ):
                raise ValueError("METRIC_COUNTER_INVALID")
        else:
            if any((self.scheduled, self.sent, self.dropped)) or (
                self.completed == 0
                or self.completed != self.success + self.failed
                or self.duration_count != self.completed
                or self.timeout > self.failed
            ):
                raise ValueError("METRIC_COUNTER_INVALID")
            if self.status_class == "success" and (self.success != self.completed or self.failed):
                raise ValueError("METRIC_COUNTER_INVALID")
            if self.status_class == "failed" and (self.failed != self.completed or self.timeout):
                raise ValueError("METRIC_COUNTER_INVALID")
            if self.status_class == "timeout" and (
                self.failed != self.completed or self.timeout != self.completed
            ):
                raise ValueError("METRIC_COUNTER_INVALID")
        return self


class MetricBatch(Contract):
    project_id: ID
    run_id: ID
    workload_id: ID
    shard_id: ID
    attempt: Attempt
    sequence: Sequence
    watermark: Annotated[datetime, Field(strict=True)]
    incomplete: StrictBool = False
    points: tuple[MetricPoint, ...] = ()

    @model_validator(mode="after")
    def coherent(self) -> Self:
        utc_second(self.watermark)
        keys = [(p.ts, p.operation, p.protocol, p.metric_kind, p.status_class) for p in self.points]
        if (
            len(set(keys)) != len(keys)
            or keys != sorted(keys)
            or any(p.ts > self.watermark for p in self.points)
        ):
            raise ValueError("METRIC_BATCH_INVALID")
        return self
