import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest
from pts_platform.datasets.allocation import RowReader, plan_unique
from pts_platform.datasets.models import Column, DatasetDefinition, DatasetLimits, ShardDemand
from pts_platform.datasets.parser import DatasetError
from pts_platform.datasets.preview import preview_dataset
from pts_platform.datasets.relations import KeyJoin
from pts_platform.datasets.storage import DatasetVersionStore


def definition(dataset_id="orders", version=1, project_id="p1", columns=None):
    return DatasetDefinition(
        project_id=project_id,
        dataset_id=dataset_id,
        version=version,
        format="csv",
        columns=columns or (Column(name="code"),),
    )


@pytest.fixture
def store(tmp_path):
    return DatasetVersionStore(tmp_path / "versions.db")


def test_upload_versions_retry_and_reopen(tmp_path, store):
    first = store.upload("p1", definition(), b"code\nprivate-value\n")
    second = store.upload("p1", definition(version=2), b"code\nnew\n")
    assert store.upload("p1", definition(), b"code\nprivate-value\n") == first
    reopened = DatasetVersionStore(tmp_path / "versions.db")
    assert reopened.metadata("p1", "orders", 1) == first
    assert reopened.read("p1", first.ref).rows == (("private-value",),)
    assert reopened.read("p1", second.ref).rows == (("new",),)
    assert preview_dataset(reopened.read("p1", first.ref)) == ({"code": "[REDACTED]"},)
    assert "private-value" not in first.model_dump_json()


def test_invalid_upload_leaves_no_version(store):
    with pytest.raises(DatasetError, match="DATASET_LIMIT_EXCEEDED"):
        store.upload("p1", definition(), b"code\nsecret\n", DatasetLimits(max_bytes=4))
    with pytest.raises(DatasetError, match="DATASET_VERSION_NOT_FOUND"):
        store.metadata("p1", "orders", 1)


def test_project_scope_and_full_reference(store):
    meta = store.upload("p1", definition(), b"code\na\n")
    other = store.upload("p2", definition(project_id="p2"), b"code\nb\n")
    assert store.metadata("p2", "orders", 1) == other
    with pytest.raises(DatasetError, match="PERMISSION_DENIED"):
        store.upload("p2", definition(), b"code\na\n")
    with pytest.raises(DatasetError, match="PERMISSION_DENIED"):
        store.read("p2", meta.ref)
    with pytest.raises(DatasetError, match="DATASET_REF_MISMATCH"):
        store.read("p1", meta.ref.model_copy(update={"content_sha256": "0" * 64}))


def test_conflicting_schema_and_content_leave_original_intact(store):
    meta = store.upload("p1", definition(), b"code\na\n")
    with pytest.raises(DatasetError, match="DATASET_VERSION_CONFLICT"):
        store.upload("p1", definition(), b"code\nb\n")
    with pytest.raises(DatasetError, match="DATASET_VERSION_CONFLICT"):
        store.upload(
            "p1", definition(columns=(Column(name="code", sensitive=False),)), b"code\na\n"
        )
    assert store.read("p1", meta.ref).rows == (("a",),)


def test_concurrent_writers_publish_only_one_version(store):
    def upload(value):
        try:
            return store.upload("p1", definition(), b"code\n" + value + b"\n")
        except DatasetError as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(upload, (b"a", b"b")))
    assert outcomes.count("DATASET_VERSION_CONFLICT") == 1
    assert store.metadata("p1", "orders", 1) in outcomes


def test_composition_uses_exact_versions_and_survives_reopen(tmp_path, store):
    base = store.upload("p1", definition(), b"code\na\nb\n")
    columns = (Column(name="code"), Column(name="qty", kind="integer"))
    source = store.upload("p1", definition("qty", columns=columns), b"code,qty\nb,3\na,2\n")
    store.upload("p1", definition("qty", 2, columns=columns), b"code,qty\nb,8\na,9\n")
    composition = ((source.ref, KeyJoin(columns=("qty",), base_key="code", source_key="code")),)
    meta = store.compose("p1", base.ref, composition, dataset_id="result", version=1)
    assert store.compose("p1", base.ref, composition, dataset_id="result", version=1) == meta
    reopened = DatasetVersionStore(tmp_path / "versions.db")
    parsed = reopened.read("p1", meta.ref)
    allocation = plan_unique(meta, "p1", "run", (ShardDemand(shard_id="s1", row_count=2),))
    reader = RowReader(parsed, allocation.allocations[0])
    assert reader.next_row().as_variables() == {"code": "a", "qty": 2}
    assert reader.next_row().as_variables() == {"code": "b", "qty": 3}
    with pytest.raises(DatasetError, match="PERMISSION_DENIED"):
        store.compose("p2", base.ref, composition, dataset_id="result", version=1)


def test_rejects_corrupted_payload(tmp_path, store):
    meta = store.upload("p1", definition(), b"code\na\n")
    with sqlite3.connect(tmp_path / "versions.db") as db:
        db.execute("UPDATE dataset_versions SET content = ?", (b"code\nb\n",))
    db.close()
    with pytest.raises(DatasetError, match="DATASET_VERSION_CORRUPT"):
        store.read("p1", meta.ref)


def test_failed_composition_leaves_no_version(store):
    base = store.upload("p1", definition(), b"code\na\n")
    columns = (Column(name="code"), Column(name="qty", kind="integer"))
    source = store.upload("p1", definition("qty", columns=columns), b"code,qty\nb,3\n")
    relation = KeyJoin(columns=("qty",), base_key="code", source_key="code")
    with pytest.raises(DatasetError, match="DATASET_LIMIT_EXCEEDED"):
        store.compose(
            "p1",
            base.ref,
            ((source.ref, relation),),
            dataset_id="result",
            version=1,
            limits=DatasetLimits(max_columns=1),
        )
    with pytest.raises(DatasetError, match="DATASET_JOIN_MISSING"):
        store.compose("p1", base.ref, ((source.ref, relation),), dataset_id="result", version=1)
    with pytest.raises(DatasetError, match="DATASET_VERSION_NOT_FOUND"):
        store.metadata("p1", "result", 1)


def test_jsonl_upload_supports_versions_above_sqlite_integer_range(store):
    schema = DatasetDefinition(
        project_id="p1",
        dataset_id="flags",
        version=2**63,
        format="jsonl",
        columns=(Column(name="enabled", kind="boolean"),),
    )
    meta = store.upload("p1", schema, b'{"enabled":true}\n')
    assert store.metadata("p1", "flags", 2**63) == meta
    assert store.read("p1", meta.ref).rows == ((True,),)
