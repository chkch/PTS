"""Seal payload-free serial observations; completion is execution evidence, never PASS."""

import argparse
import sys
from datetime import timedelta
from pathlib import Path
from typing import Annotated

from google.protobuf.json_format import ParseDict
from pydantic import AwareDatetime, Field, StrictBool, StrictInt

from pts_platform.datasets.models import Contract
from pts_platform.datasets.serial_input import validated_serial_input
from pts_platform.http_spec.models import strict_json
from pts_platform.metrics.recorder import Recorder
from pts_platform.native_metrics import HttpSample
from pts_platform.runner_proto.runner_pb2 import RunnerCommand
from pts_platform.runner_spool import RunnerSpool


class SerialRunSummary(Contract):
    transactions: Annotated[StrictInt, Field(ge=0, le=20)]
    failed_transactions: Annotated[StrictInt, Field(ge=0, le=20)]
    steps: Annotated[StrictInt, Field(ge=0, le=2000)]


class SerialMetrics(Contract):
    command: dict = Field(repr=False)
    samples: Annotated[tuple[HttpSample, ...], Field(max_length=2000)]
    complete: StrictBool
    summary: SerialRunSummary | None = None
    finished_at: AwareDatetime


def seal_serial_metrics(envelope: SerialMetrics, spool: RunnerSpool):
    command = ParseDict(envelope.command, RunnerCommand())
    plan, allocation = validated_serial_input(command, require_live=False)
    if envelope.finished_at.utcoffset() != timedelta(0):
        raise ValueError("UTC_REQUIRED")
    width = len(plan.snapshot.payload.steps)
    rows = allocation.end_row - allocation.start_row
    transaction, position, failed = 0, 0, 0
    for sample in envelope.samples:
        if (
            transaction >= rows
            or sample.index != transaction * width + position
            or sample.at + timedelta(microseconds=sample.duration_us)
            > envelope.finished_at + timedelta(milliseconds=1)
            or envelope.finished_at - sample.at > timedelta(seconds=120)
        ):
            raise ValueError("SERIAL_METRIC_SCOPE_INVALID")
        position += 1
        if sample.status != "success":
            failed += 1
        if sample.status != "success" or position == width:
            transaction += 1
            position = 0
    if envelope.complete and (
        transaction != rows
        or position != 0
        or envelope.summary is None
        or envelope.summary.transactions != rows
        or envelope.summary.failed_transactions != failed
        or envelope.summary.steps != len(envelope.samples)
    ):
        raise ValueError("SERIAL_METRIC_COMPLETION_INVALID")
    key = command.lease.key
    recorder = Recorder(
        project_id=key.project_id,
        run_id=key.run_id,
        workload_id="http-serial",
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
        raw = sys.stdin.buffer.read(2 * 1024 * 1024 + 1)
        if len(raw) > 2 * 1024 * 1024 or not args.spool.is_absolute():
            raise ValueError
        envelope = SerialMetrics.model_validate(strict_json(raw.decode()))
        seal_serial_metrics(envelope, RunnerSpool(args.spool))
    except Exception:
        print("SERIAL_METRICS_INVALID", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
