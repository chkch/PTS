"""A frozen request and an allocated row become a private finite engine batch."""

import pytest
from pts_platform.datasets.allocation import RowReader, plan_unique
from pts_platform.datasets.models import DatasetDefinition, ShardDemand
from pts_platform.datasets.parser import parse_dataset
from pts_platform.engines.batch import BatchError, prepare_batch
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


def test_prepared_batch_contains_rendered_rows_only_in_private_payload():
    dataset, allocation, snapshot = fixture()
    batch = prepare_batch(
        snapshot, RowReader(dataset, allocation), 2, secret_resolver=lambda *_: "private-token"
    )
    assert batch.count == 2
    assert batch.row_indices == (0, 1)
    assert [item["url"].split("account=")[1] for item in batch.requests] == ["first", "second"]
    assert batch.requests[0]["headers"]["authorization"] == "Bearer private-token"
    assert "private-token" not in repr(batch)
    assert "first" not in repr(batch)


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
