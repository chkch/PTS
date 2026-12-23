"""Render a finite formal plan in memory for the Go Runner's target client."""

import os
import sys

from google.protobuf.json_format import Parse

from pts_platform.http_spec.models import canonical, checksum, strict_json
from pts_platform.http_spec.runtime import prepare_request
from pts_platform.leases.plan import DatasetExecutionPlan, PublishedDatasetExecutionPlan
from pts_platform.runner_proto.runner_pb2 import RunnerCommand

from .models import Allocation
from .native_prepare import allocated_input
from .storage import DatasetStore, PostgresDatasetVersionStore

MAX_ROWS = 20
MAX_BATCH_BYTES = 256 * 1024
BLOCKED_HEADERS = frozenset(
    {
        "connection",
        "content-encoding",
        "content-length",
        "expect",
        "host",
        "keep-alive",
        "proxy-connection",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
    }
)


def validate_finite_http_snapshot(snapshot) -> None:
    spec, config = snapshot.payload.spec, snapshot.payload.config
    if (
        spec.method not in {"GET", "POST"}
        or config.follow_redirects
        or config.retries != 0
        or config.tls_verify is not True
        or config.signer_ref is not None
        or (config.auth is not None and config.auth.kind != "none")
        or any(
            header.name in BLOCKED_HEADERS or not isinstance(header.value, str)
            for header in config.headers
        )
    ):
        raise ValueError("unsupported formal request settings")


def _validated_plan(
    command: RunnerCommand, *, published_receipt: bool = False
) -> tuple[DatasetExecutionPlan, Allocation]:
    project = command.lease.key.project_id
    dataset, allocation = allocated_input(command)
    count = allocation.end_row - allocation.start_row
    if not 1 <= count <= MAX_ROWS or not command.HasField("formal_plan"):
        raise ValueError("unsupported formal plan")
    binding = command.formal_plan
    snapshot_data = strict_json(binding.snapshot_json.decode())
    plan_type: type[DatasetExecutionPlan]
    match snapshot_data:
        case {"payload": {"publication": publication}}:
            if published_receipt:
                schema_version = snapshot_data.get("schema_version")
                if type(schema_version) is not int or schema_version != 1:
                    raise ValueError("unsupported published snapshot version")
                if not isinstance(publication, dict) or publication.get("status") != "published":
                    raise ValueError("published snapshot required")
            plan_type = PublishedDatasetExecutionPlan
        case _:
            if published_receipt:
                raise ValueError("published snapshot required")
            plan_type = DatasetExecutionPlan
    plan = plan_type.model_validate({"snapshot": snapshot_data, "dataset": dataset})
    if plan.target_origin(project) != binding.target_origin or (
        checksum(plan.model_dump(mode="json")) != binding.plan_sha256
    ):
        raise ValueError("formal plan binding mismatch")

    validate_finite_http_snapshot(plan.snapshot)
    return plan, allocation


def render_plan(command: RunnerCommand, store: DatasetStore) -> bytes:
    plan, allocation = _validated_plan(command)
    project = command.lease.key.project_id
    snapshot = plan.snapshot
    config = snapshot.payload.config
    count = allocation.end_row - allocation.start_row
    reader = plan.dataset.open_reader(store, project, allocation)
    prefix = (
        f'{{"connect_timeout_ms":{config.connect_timeout_ms},'
        f'"request_timeout_ms":{config.request_timeout_ms},"rows":['
    ).encode()
    requests = []
    size = len(prefix) + 2
    for _ in range(count):
        row = reader.next_row()
        request = prepare_request(snapshot, {"data": row.as_variables()})
        item = canonical(
            {
                "index": row.row_index,
                "method": request.method,
                "url": request.url,
                "headers": dict(request.headers),
                "body": request.body.decode() if request.body is not None else None,
            }
        ).encode()
        size += len(item) + bool(requests)
        if size > MAX_BATCH_BYTES:
            raise ValueError("rendered plan exceeds its size limit")
        requests.append(item)
    return prefix + b",".join(requests) + b"]}"


def main() -> None:
    command = Parse(sys.stdin.read(), RunnerCommand())
    if sys.argv[1:] == ["--validate-published-receipt"]:
        _validated_plan(command, published_receipt=True)
        return
    if len(sys.argv) != 1:
        raise ValueError("unsupported preparation mode")
    store = PostgresDatasetVersionStore(os.environ["PTS_RUNNER_DATASET_DSN"])
    sys.stdout.buffer.write(render_plan(command, store))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit("formal plan preparation failed")
