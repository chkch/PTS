"""A frozen request and an allocated row become a private finite engine batch."""

import pytest
from pts_platform.datasets.allocation import RowReader, plan_unique
from pts_platform.datasets.models import DatasetDefinition, ReadPolicy, ShardDemand
from pts_platform.datasets.parser import DatasetError, parse_dataset
from pts_platform.datasets.relations import RowAlignment, compose_dataset
from pts_platform.engines.batch import BatchError, prepare_batch, run_batch
from pts_platform.http_spec.models import HttpConfig, HttpRequestSpec, Layer, SecretRef
from pts_platform.http_spec.resolver import resolve_http


def fixture():
    dataset = parse_dataset(
        b"account\nfirst\nsecond\n",
        DatasetDefinition(
            project_id="p", dataset_id="d", version=1, format="csv", columns=({"name": "account"},)
        ),
    )
    allocation = plan_unique(
        dataset.metadata, "p", "r", (ShardDemand(shard_id="s", row_count=2),)
    ).allocations[0]
    snapshot = resolve_http(
        HttpRequestSpec(
            project_id="p",
            request_id="echo",
            path="/v1/echo",
            query=(
                {"name": "namespace", "value": "batch"},
                {"name": "account", "value": "${data.account}"},
            ),
        ),
        (
            Layer(
                scope="environment",
                config=HttpConfig(
                    base_url="http://127.0.0.1:19001",
                    auth={"kind": "bearer", "token": SecretRef(secret_id="token", version=1)},
                    connect_timeout_ms=3000,
                    request_timeout_ms=3000,
                ),
            ),
        ),
    )
    return dataset, allocation, snapshot


@pytest.mark.parametrize(
    "policy,indices,accounts",
    [
        (None, (0, 1), ["first", "second"]),
        (ReadPolicy(order="random", seed=1), (1, 0), ["second", "first"]),
    ],
    ids=["sequential", "seeded-random"],
)
def test_prepared_batch_contains_rendered_rows_only_in_private_payload(policy, indices, accounts):
    dataset, allocation, snapshot = fixture()
    batch = prepare_batch(
        snapshot,
        RowReader(dataset, allocation, policy),
        2,
        secret_resolver=lambda *_: "private-token",
    )
    assert batch.count == 2
    assert batch.row_indices == indices
    assert [item["url"].split("account=")[1] for item in batch.requests] == accounts
    assert batch.requests[0]["headers"]["authorization"] == "Bearer private-token"
    assert "private-token" not in repr(batch)
    assert "first" not in repr(batch)


def test_composed_dataset_keeps_row_and_reference_through_batch_rendering():
    accounts, old_allocation, snapshot = fixture()
    base = parse_dataset(
        b"id\na\nb\n",
        DatasetDefinition(
            project_id="p", dataset_id="base", version=1, format="csv", columns=({"name": "id"},)
        ),
    )
    combined = compose_dataset(
        base,
        ((accounts, RowAlignment(columns=("account",))),),
        dataset_id="combined",
        version=1,
    )
    with pytest.raises(DatasetError, match="DATASET_ALLOCATION_MISMATCH"):
        RowReader(combined, old_allocation)
    allocation = plan_unique(
        combined.metadata, "p", "r", (ShardDemand(shard_id="s", row_count=2),)
    ).allocations[0]
    batch = prepare_batch(
        snapshot,
        RowReader(combined, allocation, ReadPolicy(order="random", seed=1)),
        2,
        secret_resolver=lambda *_: "private-token",
    )
    assert batch.dataset_ref == combined.metadata.ref
    assert batch.row_indices == (1, 0)
    assert [item["url"].split("account=")[1] for item in batch.requests] == ["second", "first"]


def test_bad_scope_and_unsupported_controls_fail_closed():
    dataset, allocation, snapshot = fixture()
    with pytest.raises(BatchError, match="PROJECT_MISMATCH"):
        prepare_batch(
            snapshot.model_copy(
                update={
                    "payload": snapshot.payload.model_copy(
                        update={
                            "spec": snapshot.payload.spec.model_copy(update={"project_id": "other"})
                        }
                    )
                }
            ),
            RowReader(dataset, allocation),
            1,
            secret_resolver=lambda *_: "token",
        )
    with pytest.raises(BatchError, match="ENGINE_FEATURE_UNSUPPORTED"):
        prepare_batch(
            snapshot.model_copy(
                update={
                    "payload": snapshot.payload.model_copy(
                        update={"config": snapshot.payload.config.model_copy(update={"retries": 1})}
                    )
                }
            ),
            RowReader(dataset, allocation),
            1,
            secret_resolver=lambda *_: "token",
        )


def test_missing_secret_never_starts_batch():
    dataset, allocation, snapshot = fixture()
    with pytest.raises(ValueError, match="SECRET_RESOLVER_REQUIRED"):
        prepare_batch(snapshot, RowReader(dataset, allocation), 1)


def test_engine_metric_samples_use_fixed_buckets_and_mark_partial_data(tmp_path):
    import json

    from pts_platform.engines.snapshot_metrics import collect_engine_metrics
    from pts_platform.metrics import Recorder, aggregate

    def point(metric, value, status=None):
        return json.dumps(
            {
                "type": "Point",
                "metric": metric,
                "data": {
                    "time": "2026-01-01T00:00:00.123Z",
                    "value": value,
                    "tags": {"outcome": status} if status is not None else {},
                },
            }
        )

    samples = tmp_path / "telemetry.jsonl"
    samples.write_text(
        "\n".join(
            [
                point("pts_http_start", 1),
                point("pts_http_complete", 100, "failed"),
                point("pts_http_start", 1),
                point("pts_http_complete", 101, "timeout"),
            ]
        )
    )

    def collect(expected_failures):
        recorder = Recorder(project_id="p", run_id="r", workload_id="w", shard_id="s", attempt=1)
        return aggregate(
            (
                collect_engine_metrics(
                    samples,
                    recorder,
                    "echo",
                    expected_count=2,
                    expected_failures=expected_failures,
                ),
            )
        )

    totals = collect(2)
    assert not totals.incomplete
    assert (totals.scheduled, totals.sent, totals.completed, totals.failed, totals.timeout) == (
        2,
        2,
        2,
        2,
        1,
    )
    assert totals.duration_sum_us == 201
    # 100 µs closes the underflow bucket; 101 µs opens the first v2 log bucket.
    assert totals.bucket_counts[:3] == (1, 1, 0)
    assert totals.histogram_schema == 2
    assert collect(1).incomplete

    samples.write_text(point("pts_http_start", 1) + "\n{bad json")
    partial = collect(None)
    assert (partial.sent, partial.completed, partial.incomplete) == (1, 0, True)

    samples.unlink()
    missing = collect(None)
    assert (missing.sent, missing.completed, missing.incomplete) == (0, 0, True)


@pytest.mark.parametrize(
    "bad_line",
    [
        "[" * 4096 + "]" * 4096,
        '{"type":"Point","metric":"pts_http_start",'
        '"data":{"time":"0001-01-01T00:00:00+01:00","value":1}}',
        '{"type":"Point","metric":"pts_http_start",'
        '"data":{"time":"2026-01-01T00:00:00Z","value":0,"value":1}}',
    ],
    ids=["nesting", "utc-underflow", "ambiguous-counter"],
)
def test_bad_snapshot_sample_preserves_the_remaining_slo_evidence(tmp_path, bad_line):
    from pts_platform.engines.snapshot_metrics import collect_engine_metrics
    from pts_platform.metrics import Recorder, aggregate

    path = tmp_path / "telemetry.jsonl"
    path.write_text(
        bad_line + "\n"
        '{"type":"Point","metric":"pts_http_complete",'
        '"data":{"time":"2026-01-01T00:00:00Z","value":25,"tags":{"outcome":"success"}}}\n'
    )
    recorder = Recorder(
        project_id="p",
        run_id="r",
        workload_id="w",
        shard_id="s",
        attempt=1,
        slo_thresholds_us=(25,),
    )
    batch = collect_engine_metrics(path, recorder, "echo", expected_count=1, expected_failures=0)
    totals = aggregate((batch,))
    assert (totals.sent, totals.completed, totals.slo_counts, totals.incomplete) == (
        0,
        1,
        (1,),
        True,
    )
    assert totals.judge(0.99, 25) == "INCONCLUSIVE"


@pytest.mark.parametrize("engine", ["k6", "locust"])
def test_run_batch_freezes_slo_thresholds_into_schema_v2_telemetry(tmp_path, engine):
    import gzip

    from pts_platform.engines.smoke import VERSIONS
    from pts_platform.engines.snapshot_metrics import SnapshotTelemetry
    from pts_platform.metrics import MetricBatch
    from pts_platform.runner_spool import RunnerSpool
    from pydantic import TypeAdapter

    dataset, allocation, snapshot = fixture()
    batch = prepare_batch(
        snapshot, RowReader(dataset, allocation), 2, secret_resolver=lambda *_: "token"
    )
    # The fake engine reports the two completions a real engine writes as samples.
    samples = [
        {
            "type": "Point",
            "metric": "pts_http_start",
            "data": {"time": "2026-01-01T00:00:00.100Z", "value": 1, "tags": {}},
        },
        *[
            {
                "type": "Point",
                "metric": "pts_http_complete",
                "data": {
                    "time": "2026-01-01T00:00:00.200Z",
                    "value": duration,
                    "tags": {"outcome": "success"},
                },
            }
            for duration in (50, 900)
        ],
    ]
    binary = tmp_path / f"fake-{engine}"
    binary.write_text(
        "#!/usr/bin/env python3\nimport json,sys\nfrom pathlib import Path\n"
        "if 'version' in sys.argv or '--version' in sys.argv:\n"
        f"    print('{engine} {VERSIONS[engine]}');sys.exit(0)\n"
        "Path('result.json').write_text(json.dumps({'engine': "
        f"'{engine}', 'requests': 2, 'failed': 0}}))\n"
        "Path('telemetry.jsonl').write_text('\\n'.join(json.dumps(item) for item in "
        + repr(samples)
        + "))\n"
    )
    binary.chmod(0o755)
    spool = RunnerSpool(tmp_path / "spool.sqlite")
    thresholds = [1000, 100]
    telemetry = SnapshotTelemetry(
        spool=spool,
        workload_id="w",
        shard_id="s",
        attempt=1,
        operation="echo",
        slo_thresholds_us=thresholds,
    )
    thresholds.reverse()

    run_batch(batch, engine, binary, tmp_path / "work", telemetry=telemetry)

    uploaded = []

    def receive(scope, body, *, encoding):
        payload = gzip.decompress(body) if encoding == "gzip" else body
        uploaded.extend(TypeAdapter(tuple[MetricBatch, ...]).validate_json(payload))
        return ()

    spool.upload_once(receive)
    (uploaded_batch,) = uploaded
    assert uploaded_batch.slo_thresholds_us == (1000, 100)
    assert [point.status_class for point in uploaded_batch.points] == ["all", "success"]
    point = uploaded_batch.points[1]
    assert (point.histogram_schema, point.slo_counts) == (2, (2, 1))
    assert (point.completed, point.duration_count) == (2, 2)

    invalid = SnapshotTelemetry(
        spool=spool,
        workload_id="w",
        shard_id="s",
        attempt=1,
        operation="echo",
        slo_thresholds_us=(-1,),
    )
    with pytest.raises(ValueError, match="METRIC_SLO_INVALID"):
        run_batch(batch, engine, binary, tmp_path / "rejected", telemetry=invalid)
    assert not (tmp_path / "rejected").exists()
