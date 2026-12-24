"""Bounded private parameter handoff for a complete fixed serial command."""

import os
import sys
from datetime import UTC, datetime

from google.protobuf.json_format import Parse

from pts_platform.http_spec.models import canonical, checksum, strict_json
from pts_platform.leases.plan import SerialDatasetExecutionPlan
from pts_platform.runner_proto.runner_pb2 import LEASE_NOTICE_TYPE_RESERVED, RunnerCommand
from pts_platform.serial_runtime import MAX_SNAPSHOT_BYTES, SerialTransaction

from .native_plan import MAX_ROWS
from .native_prepare import allocated_input
from .storage import DatasetStore, PostgresDatasetVersionStore

RUNTIME_PROFILE = "pts-serial-runtime-v1"

MAX_INPUT_BYTES = 2 * 1024 * 1024
MAX_OUTPUT_BYTES = 2 * 1024 * 1024


def validated_serial_input(command: RunnerCommand, *, require_live: bool = True):
    """Verify the immutable command binding without opening the parameter store."""
    if (
        command.command_id <= 0
        or command.lease.fencing_token <= 0
        or command.lease.key.attempt <= 0
        or command.notice_type != LEASE_NOTICE_TYPE_RESERVED
        or command.HasField("formal_plan")
        or not command.HasField("serial_plan")
        or not command.lease.HasField("expires_at")
        or (require_live and command.lease.expires_at.ToDatetime(tzinfo=UTC) <= datetime.now(UTC))
    ):
        raise ValueError("invalid serial command")
    dataset, allocation = allocated_input(command)
    if not 1 <= allocation.end_row - allocation.start_row <= MAX_ROWS:
        raise ValueError("unsupported serial row count")
    wire = command.serial_plan
    if len(wire.plan_json) > MAX_SNAPSHOT_BYTES:
        raise ValueError("serial plan exceeds limit")
    plan = SerialDatasetExecutionPlan.model_validate(strict_json(wire.plan_json.decode()))
    if (
        plan.dataset != dataset
        or plan.snapshot.payload.project_id != command.lease.key.project_id
        or checksum(plan.model_dump(mode="json")) != wire.plan_sha256
    ):
        raise ValueError("serial input binding mismatch")
    return plan, allocation


def prepare_serial_input(command: RunnerCommand, store: DatasetStore) -> bytes:
    """Read only assigned rows; the returned values must stay on private process pipes."""
    plan, allocation = validated_serial_input(command)
    needed = {
        column for step in plan.snapshot.payload.steps for column in step.data_variables.values()
    }
    reader = plan.dataset.open_reader(store, command.lease.key.project_id, allocation)
    rows = []
    for position in range(allocation.start_row, allocation.end_row):
        row = reader.next_row()
        variables = row.as_variables()
        values = {column: variables[column] for column in sorted(needed) if column in variables}
        # Validate scalar values and shared transaction budgets before any target traffic.
        transaction = SerialTransaction.from_plan(plan, data_values=values)
        transaction.close()
        rows.append({"row_index": position, "source_row_index": row.row_index, "data": values})
    payload = canonical({"rows": rows}).encode()
    if len(payload) > MAX_OUTPUT_BYTES:
        raise ValueError("serial input exceeds limit")
    return payload


def main() -> None:
    if sys.argv[1:] == ["--runtime-profile"]:
        print(RUNTIME_PROFILE)
        return
    if len(sys.argv) != 1:
        raise ValueError("unsupported serial input arguments")
    encoded = sys.stdin.buffer.read(MAX_INPUT_BYTES + 1)
    if len(encoded) > MAX_INPUT_BYTES:
        raise ValueError("serial command exceeds limit")
    command = Parse(encoded.decode(), RunnerCommand())
    store = PostgresDatasetVersionStore(os.environ["PTS_RUNNER_DATASET_DSN"])
    sys.stdout.buffer.write(prepare_serial_input(command, store))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit("serial dataset preparation failed")
