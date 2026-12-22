"""Run each native engine from a frozen snapshot and allocated secret-bearing rows."""

import gzip
import hashlib
import hmac
import json
import os
import selectors
import subprocess
import uuid
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener

from pts_platform.datasets.allocation import RowReader, plan_unique
from pts_platform.datasets.models import DatasetDefinition, ShardDemand
from pts_platform.datasets.parser import parse_dataset
from pts_platform.engines.batch import fixture_wire_digest, prepare_batch, run_batch
from pts_platform.engines.snapshot_metrics import SnapshotTelemetry
from pts_platform.engines.truth import http_totals
from pts_platform.http_spec.models import HttpConfig, HttpRequestSpec, Layer, ProfileRef, SecretRef
from pts_platform.http_spec.resolver import resolve_http
from pts_platform.http_spec.runtime import RuntimeSigner
from pts_platform.ingest import BatchKey, IngestScope
from pts_platform.metrics import MetricBatch, aggregate
from pts_platform.runner_spool import RunnerSpool
from pydantic import TypeAdapter

root = Path(__file__).resolve().parents[1]
run_root = root / ".local/poc" / ("snapshot-engines-" + uuid.uuid4().hex)
run_root.mkdir(parents=True, mode=0o700)
opener = build_opener(ProxyHandler({}))
metric_payload = TypeAdapter(tuple[MetricBatch, ...])
mock_log = open(run_root / "mock.stderr.log", "wb")
mock = subprocess.Popen(
    [str(root / ".local/bin/mock-http")], stdout=subprocess.PIPE, stderr=mock_log
)
selector = selectors.DefaultSelector()
selector.register(mock.stdout, selectors.EVENT_READ)
try:
    if not selector.select(timeout=5):
        raise RuntimeError("MOCK_START_TIMEOUT")
    origin = json.loads(mock.stdout.readline())["address"]
    records = []
    for engine in ("k6", "locust"):
        for case in ("success", "assertion_failure", "numeric_equal", "type_mismatch"):
            namespace = "batch-" + uuid.uuid4().hex[:12]
            sentinel = "private-" + uuid.uuid4().hex
            definition = DatasetDefinition(
                project_id="p",
                dataset_id="accounts",
                version=1,
                format="csv",
                columns=({"name": "account"},),
            )
            dataset = parse_dataset(
                ("account\n" + sentinel + "-1\n" + sentinel + "-2\n").encode(), definition
            )
            allocation = plan_unique(
                dataset.metadata, "p", "r", (ShardDemand(shard_id="s", row_count=2),)
            ).allocations[0]
            signer_ref = ProfileRef(asset_id="fixture-sign", version=1, content_sha256="b" * 64)
            snapshot = resolve_http(
                HttpRequestSpec(
                    project_id="p",
                    request_id="echo",
                    method="POST",
                    path="/v1/verify/${data.account}",
                    query=(
                        {"name": "namespace", "value": namespace},
                        {"name": "account", "value": "${data.account}"},
                    ),
                    body_json='{"account":"${data.account}"}',
                ),
                (
                    Layer(
                        scope="environment",
                        config=HttpConfig(
                            base_url=origin,
                            connect_timeout_ms=3000,
                            request_timeout_ms=3000,
                            auth={
                                "kind": "bearer",
                                "token": SecretRef(secret_id="fixture", version=1),
                            },
                            signer_ref=signer_ref,
                            headers=({"name": "Content-Type", "value": "application/json"},),
                        ),
                    ),
                ),
            )

            def sign(request):
                value = hmac.new(
                    b"fixture-key",
                    request.method.encode()
                    + request.url.encode()
                    + (request.body or b"")
                    + dict(request.headers)["authorization"].encode(),
                    hashlib.sha256,
                ).hexdigest()
                return (("X-Fixture-Signature", value),)

            batch = prepare_batch(
                snapshot,
                RowReader(dataset, allocation),
                2,
                secret_resolver=lambda *_, value=sentinel: value,
                signer=RuntimeSigner(signer_ref, sign),
                expected_json_path=("code",) if case == "numeric_equal" else ("ok",),
                expected_json={
                    "success": "true",
                    "assertion_failure": "false",
                    "numeric_equal": "1.0",
                    "type_mismatch": "1",
                }[case],
            )
            digests = [fixture_wire_digest(item) for item in batch.requests]
            with opener.open(
                Request(
                    origin + "/__admin/expect?namespace=" + namespace,
                    data=json.dumps({"digests": digests}).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                ),
                timeout=2,
            ) as response:
                assert json.load(response) == {"ready": True}
            directory = run_root / (engine + "-" + case)
            spool = RunnerSpool(run_root / (engine + "-" + case + ".sqlite"))
            result = run_batch(
                batch,
                engine,
                root / (".local/bin/k6" if engine == "k6" else ".venv/bin/locust"),
                directory,
                timeout_seconds=12,
                telemetry=SnapshotTelemetry(
                    spool=spool,
                    workload_id="snapshot",
                    shard_id="s",
                    attempt=1,
                    operation="echo",
                    # One microsecond is never met and one second always is on the loopback Mock.
                    slo_thresholds_us=(1, 1_000_000),
                ),
            )
            with opener.open(origin + "/__admin/stats?namespace=" + namespace, timeout=2) as r:
                counts = http_totals(json.load(r))
            with opener.open(
                origin + "/__admin/verification?namespace=" + namespace, timeout=2
            ) as r:
                verification = json.load(r)
            expected_failed = 0 if case in {"success", "numeric_equal"} else 2
            if (
                result.requests != 2
                or result.failed != expected_failed
                or result.status
                != ("COMPLETED" if case in {"success", "numeric_equal"} else "FAILED")
                or counts != {"received": 2, "completed": 2, "failed": 0}
                or verification != {"received": 2, "matched": 2, "mismatched": 0}
            ):
                raise RuntimeError(
                    f"BATCH_CONFORMANCE_FAILED {engine}/{case}: {result}, {counts}, {verification}"
                )
            uploaded = []

            def receive(scope, body, *, encoding, secret=sentinel, batches=uploaded):
                if scope != IngestScope(project_id="p", run_id="r", workload_id="snapshot"):
                    raise RuntimeError("BATCH_TELEMETRY_SCOPE_MISMATCH")
                if encoding == "gzip":
                    body = gzip.decompress(body)
                if secret.encode() in body:
                    raise RuntimeError("SECRET_IN_TELEMETRY")
                batches.extend(metric_payload.validate_json(body))
                return tuple(BatchKey.from_batch(item) for item in batches)

            spool.upload_once(receive)
            metrics = aggregate(uploaded, expected_producers={("s", 1)})
            if (
                metrics.incomplete
                or (metrics.scheduled, metrics.sent, metrics.completed) != (2, 2, 2)
                or metrics.failed != expected_failed
                or metrics.success != 2 - expected_failed
                or metrics.duration_count != 2
                or sum(metrics.bucket_counts) != 2
            ):
                raise RuntimeError(f"BATCH_TELEMETRY_FAILED {engine}/{case}: {metrics}")
            lower, upper = metrics.quantile(1.0)
            if (
                metrics.histogram_schema != 2
                or metrics.slo_counts != (0, 2)
                or upper is None
                or (lower > 0 and (upper - lower) * 100 > 5 * lower + 100)
            ):
                raise RuntimeError(f"BATCH_TELEMETRY_SCHEMA_FAILED {engine}/{case}: {metrics}")
            hashes = {}
            for artifact in directory.iterdir():
                if artifact.is_file():
                    content = artifact.read_bytes()
                    if sentinel.encode() in content:
                        raise RuntimeError("SECRET_IN_ARTIFACT")
                    hashes[artifact.name] = hashlib.sha256(content).hexdigest()
            records.append(
                {
                    "engine": engine,
                    "case": case,
                    "requests": result.requests,
                    "failed": result.failed,
                    "ground_truth": counts,
                    "verification": verification,
                    "metrics": {
                        "scheduled": metrics.scheduled,
                        "sent": metrics.sent,
                        "completed": metrics.completed,
                        "failed": metrics.failed,
                        "histogram_schema": metrics.histogram_schema,
                        "slo_counts": metrics.slo_counts,
                        "bucket_counts": metrics.bucket_counts,
                        "p100_interval_us": [lower, upper],
                        "incomplete": metrics.incomplete,
                    },
                    "artifacts_sha256": hashes,
                }
            )
            print(engine, case, result.status, flush=True)
    report = {
        "profile": "cloud-loopback-fixture",
        "platform": os.uname().sysname + "-" + os.uname().machine,
        "cases": records,
        "limitations": [
            "finite single-user only",
            "no capacity certification",
            "no production secret or distributed execution",
        ],
    }
    (run_root / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    print("REPORT=" + str(run_root / "report.json"))
finally:
    selector.close()
    mock.terminate()
    try:
        mock.wait(timeout=3)
    except subprocess.TimeoutExpired:
        mock.kill()
        mock.wait(timeout=2)
    mock.stdout.close()
    mock_log.close()
