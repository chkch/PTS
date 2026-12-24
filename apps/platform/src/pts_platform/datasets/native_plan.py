"""Render a finite formal plan in memory for the Go Runner's target client."""

import os
import sys

from google.protobuf.json_format import Parse

from pts_platform.http_spec.models import SecretRef, canonical, checksum, strict_json
from pts_platform.http_spec.runtime import (
    prepare_request,
    runtime_secret_headers,
    runtime_secret_references,
)
from pts_platform.leases.plan import DatasetExecutionPlan, PublishedDatasetExecutionPlan
from pts_platform.runner_proto.runner_pb2 import (
    ResolveRuntimeSecretsRequest,
    RunnerCommand,
    RuntimeSecretReference,
    SerialStepIdentity,
)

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


def validate_finite_http_snapshot(
    snapshot, *, secret_refs: bool = False, serial_step: bool = False
) -> None:
    spec, config = snapshot.payload.spec, snapshot.payload.config
    if (
        spec.method not in {"GET", "POST"}
        or config.follow_redirects
        or config.retries != 0
        or config.tls_verify is not True
        or config.signer_ref is not None
        or (config.auth is not None and config.auth.kind != "none" and not secret_refs)
        or any(
            header.name in BLOCKED_HEADERS
            or not (
                isinstance(header.value, str)
                or (secret_refs and isinstance(header.value, SecretRef))
            )
            for header in config.headers
        )
    ):
        raise ValueError("unsupported formal request settings")
    refs = runtime_secret_references(snapshot)
    if (
        len(refs) > 64
        or len(runtime_secret_headers(snapshot)) > 128
        or any(ref.version > 2**63 - 1 for ref in refs)
    ):
        raise ValueError("unsupported runtime secret references")
    probe = ResolveRuntimeSecretsRequest(
        command_id=2**63 - 1,
        fencing_token=2**63 - 1,
        plan_sha256="f" * 64,
        references=[RuntimeSecretReference(**ref.model_dump()) for ref in refs],
    )
    if serial_step:
        probe.step.CopyFrom(
            SerialStepIdentity(
                plan_sha256="f" * 64,
                step_number=100,
                step_sha256="f" * 64,
                row_index=2**63 - 1,
                revision=2**63 - 1,
            )
        )
    if probe.ByteSize() > 16 * 1024:
        raise ValueError("runtime secret request exceeds control limit")


def _validated_plan(
    command: RunnerCommand, *, published_receipt: bool = False, secret_refs: bool = False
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

    validate_finite_http_snapshot(plan.snapshot, secret_refs=secret_refs)
    return plan, allocation


def render_plan(
    command: RunnerCommand, store: DatasetStore, *, defer_secrets: bool = False
) -> bytes:
    plan, allocation = _validated_plan(command, secret_refs=defer_secrets)
    if defer_secrets and not isinstance(plan, PublishedDatasetExecutionPlan):
        raise ValueError("runtime secrets require fixed publication")
    project = command.lease.key.project_id
    snapshot = plan.snapshot
    config = snapshot.payload.config
    count = allocation.end_row - allocation.start_row
    reader = plan.dataset.open_reader(store, project, allocation)
    secret_headers = (
        [
            {"name": name, "ref": ref.model_dump(mode="json"), "prefix": prefix}
            for name, ref, prefix in runtime_secret_headers(snapshot)
        ]
        if defer_secrets
        else []
    )
    prefix = (
        canonical(
            {
                "connect_timeout_ms": config.connect_timeout_ms,
                "request_timeout_ms": config.request_timeout_ms,
                **({"secret_headers": secret_headers} if defer_secrets else {}),
            }
        ).encode()[:-1]
        + b',"rows":['
    )
    requests = []
    size = len(prefix) + 2
    for _ in range(count):
        row = reader.next_row()
        request = prepare_request(
            snapshot,
            {"data": row.as_variables()},
            secret_resolver=(lambda *_: "pts-deferred-runtime-secret") if defer_secrets else None,
        )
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
    deferred = sys.argv[1:] == ["--defer-runtime-secrets"]
    if len(sys.argv) != 1 and not deferred:
        raise ValueError("unsupported preparation mode")
    store = PostgresDatasetVersionStore(os.environ["PTS_RUNNER_DATASET_DSN"])
    sys.stdout.buffer.write(render_plan(command, store, defer_secrets=deferred))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit("formal plan preparation failed")
