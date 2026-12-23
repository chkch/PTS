"""Seal bounded, payload-free Native HTTP observations into the existing durable spool."""

import argparse
import sys
from datetime import timedelta
from pathlib import Path
from typing import Annotated, Literal

from google.protobuf.json_format import ParseDict
from pydantic import AwareDatetime, Field, StrictBool, StrictInt, field_validator, model_validator

from pts_platform.datasets.models import Contract
from pts_platform.datasets.native_plan import _validated_plan
from pts_platform.http_spec.models import strict_json
from pts_platform.metrics.recorder import Recorder
from pts_platform.runner_proto.runner_pb2 import RunnerCommand
from pts_platform.runner_spool import RunnerSpool

Count = Annotated[StrictInt, Field(ge=0, le=2**63 - 1)]


class HttpSample(Contract):
    index: Count
    at: AwareDatetime
    sent: StrictBool
    status: Literal["success", "failed", "timeout"]
    duration_us: Annotated[StrictInt, Field(ge=0, le=120_000_000)]
    bytes_sent: Count
    bytes_received: Annotated[StrictInt, Field(ge=0, le=1024 * 1024 + 1)]

    @field_validator("at")
    @classmethod
    def utc_only(cls, value):
        if value.utcoffset() != timedelta(0):
            raise ValueError("UTC_REQUIRED")
        return value

    @model_validator(mode="after")
    def unsent(self):
        if not self.sent and (self.status == "success" or self.bytes_sent or self.bytes_received):
            raise ValueError("UNSENT_SAMPLE_INVALID")
        return self


class NativeMetrics(Contract):
    command: dict = Field(repr=False)
    samples: Annotated[tuple[HttpSample, ...], Field(max_length=20)]
    complete: StrictBool
    finished_at: AwareDatetime


def seal_native_metrics(envelope: NativeMetrics, spool: RunnerSpool):
    command = ParseDict(envelope.command, RunnerCommand())
    _, allocation = _validated_plan(command, secret_refs=True)
    key = command.lease.key
    rows = allocation.end_row - allocation.start_row
    if envelope.finished_at.utcoffset() != timedelta(0):
        raise ValueError("UTC_REQUIRED")
    seen = set()
    for sample in envelope.samples:
        if (
            sample.index in seen
            or not allocation.start_row <= sample.index < allocation.end_row
            or sample.at + timedelta(microseconds=sample.duration_us)
            > envelope.finished_at + timedelta(milliseconds=1)
        ):
            raise ValueError("NATIVE_METRIC_SCOPE_INVALID")
        seen.add(sample.index)
    if envelope.complete and (
        len(seen) != rows
        or any(not sample.sent or sample.status != "success" for sample in envelope.samples)
    ):
        raise ValueError("NATIVE_METRIC_COMPLETION_INVALID")
    recorder = Recorder(
        project_id=key.project_id,
        run_id=key.run_id,
        workload_id="http",
        shard_id=key.shard_id,
        attempt=key.attempt,
    )
    for sample in envelope.samples:
        recorder.record_scheduled(sample.at, "request")
        if sample.sent:
            recorder.record_sent(sample.at, "request")
            recorder.record_completed(
                sample.at,
                "request",
                sample.status,
                sample.duration_us,
                sample.bytes_sent,
                sample.bytes_received,
            )
        else:
            recorder.record_dropped(sample.at, "request")
    if not envelope.complete:
        recorder.mark_incomplete()
    cutoff = envelope.finished_at.replace(microsecond=0) + timedelta(seconds=1)
    batch = recorder.flush_before(cutoff)
    spool.enqueue(batch)
    return batch


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spool", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        raw = sys.stdin.buffer.read(512 * 1024 + 1)
        if len(raw) > 512 * 1024 or not args.spool.is_absolute():
            raise ValueError
        envelope = NativeMetrics.model_validate(strict_json(raw.decode("utf-8")))
        seal_native_metrics(envelope, RunnerSpool(args.spool))
    except Exception:
        print("NATIVE_METRICS_INVALID", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
