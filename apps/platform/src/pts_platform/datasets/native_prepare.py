"""Resolve a single mTLS Runner command in a trusted local subprocess."""

import json
import os
import sys

from google.protobuf.json_format import Parse

from pts_platform.runner_proto.runner_pb2 import RunnerCommand

from .execution import DatasetExecutionConfig
from .models import Allocation, DatasetRef, ReadPolicy
from .storage import PostgresDatasetVersionStore


def allocated_input(command: RunnerCommand) -> tuple[DatasetExecutionConfig, Allocation]:
    key = command.lease.key
    data = command.dataset_input
    ref = DatasetRef(
        project_id=data.ref.project_id,
        dataset_id=data.ref.dataset_id,
        version=data.ref.version,
        content_sha256=data.ref.content_sha256,
        schema_sha256=data.ref.schema_sha256,
    )
    policy = data.read_policy
    config = DatasetExecutionConfig(
        dataset_ref=ref,
        read_policy=ReadPolicy(
            mode=policy.mode,
            exhaustion=policy.exhaustion,
            order=policy.order,
            seed=int(policy.seed) if policy.HasField("seed") else None,
        ),
    )
    allocation = Allocation(
        run_id=key.run_id,
        shard_id=key.shard_id,
        dataset_ref=ref,
        start_row=data.start_row,
        end_row=data.end_row,
    )
    return config, allocation


def main() -> None:
    command = Parse(sys.stdin.read(), RunnerCommand())
    config, allocation = allocated_input(command)
    store = PostgresDatasetVersionStore(os.environ["PTS_RUNNER_DATASET_DSN"])
    reader = config.open_reader(store, command.lease.key.project_id, allocation)
    rows = []
    for _ in range(allocation.start_row, allocation.end_row):
        row = reader.next_row()
        variables = row.as_variables()
        rows.append({"index": row.row_index, "values": list(variables.values())})
    json.dump({"columns": list(variables), "rows": rows}, sys.stdout, ensure_ascii=False)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        # Parser and database diagnostics can carry parameter values or credentials.
        sys.exit("dataset preparation failed")
