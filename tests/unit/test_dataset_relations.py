import json

import pytest
from pts_platform.datasets.allocation import RowReader, plan_unique
from pts_platform.datasets.models import (
    DatasetDefinition,
    DatasetLimits,
    ReadPolicy,
    ShardDemand,
)
from pts_platform.datasets.parser import DatasetError, parse_dataset
from pts_platform.datasets.preview import preview_dataset
from pts_platform.datasets.relations import KeyJoin, RowAlignment, compose_dataset

BASE = parse_dataset(
    b"id,qty\na,1\nb,2\na,3\n",
    DatasetDefinition(
        project_id="p",
        dataset_id="base",
        version=1,
        format="csv",
        columns=({"name": "id"}, {"name": "qty", "kind": "integer"}),
    ),
)


def extra(rows, *, project="p", key_kind="string"):
    return parse_dataset(
        b"".join(json.dumps(row).encode() + b"\n" for row in rows),
        DatasetDefinition(
            project_id=project,
            dataset_id="extra",
            version=1,
            format="jsonl",
            columns=(
                {"name": "key", "kind": key_kind, "nullable": True},
                {"name": "label"},
            ),
        ),
    )


def test_align_multiple_inputs_before_sharding():
    labels = extra([{"key": "a", "label": "one"}, {"key": "b", "label": "two"}])
    result = compose_dataset(
        BASE,
        (
            (labels, RowAlignment(columns=("label",), length="recycle")),
            (labels, RowAlignment(columns=("key",), length="recycle")),
        ),
        dataset_id="combined",
        version=1,
    )
    assert result.rows == (("a", 1, "one", "a"), ("b", 2, "two", "b"), ("a", 3, "one", "a"))
    demands = (ShardDemand(shard_id="a", row_count=1), ShardDemand(shard_id="b", row_count=2))
    allocation = plan_unique(result.metadata, "p", "run", demands).allocations[1]
    reader = RowReader(result, allocation, ReadPolicy(order="random", seed=9))
    for _ in range(2):
        row = reader.next_row()
        assert row.as_variables()["label"] == result.rows[row.row_index][2]
    assert preview_dataset(result)[0]["label"] == "[REDACTED]"
    assert "one" not in result.model_dump_json()


@pytest.mark.parametrize(("duplicate", "label"), [("first", "first"), ("last", "last")])
def test_key_join_handles_duplicates_missing_and_null_keys(duplicate, label):
    labels = extra(
        [
            {"key": None, "label": "ignored"},
            {"key": "a", "label": "first"},
            {"key": "a", "label": "last"},
        ]
    )
    relation = KeyJoin(
        columns=("label",),
        base_key="id",
        source_key="key",
        duplicate=duplicate,
        missing="null",
    )
    combined = compose_dataset(BASE, ((labels, relation),), dataset_id="combined", version=1)
    assert combined.rows == (("a", 1, label), ("b", 2, None), ("a", 3, label))
    assert combined.metadata.columns[-1].nullable
    assert (
        combined.metadata.ref
        == compose_dataset(
            BASE,
            ((labels, relation),),
            dataset_id="combined",
            version=1,
        ).metadata.ref
    )


@pytest.mark.parametrize(
    ("scenario", "code"),
    [
        ("length", "DATASET_LENGTH_MISMATCH"),
        ("longer", "DATASET_LENGTH_MISMATCH"),
        ("duplicate", "DATASET_JOIN_DUPLICATE"),
        ("missing", "DATASET_JOIN_MISSING"),
        ("project", "PERMISSION_DENIED"),
        ("key_type", "DATASET_JOIN_KEY_TYPE"),
        ("unknown_column", "DATASET_RELATION_COLUMN_UNKNOWN"),
        ("collision", "DATASET_RELATION_COLUMN_CONFLICT"),
        ("size", "DATASET_LIMIT_EXCEEDED"),
    ],
)
def test_composition_rejects_invalid_inputs(scenario, code):
    raw = [{"key": "a", "label": "private"}]
    if scenario == "duplicate":
        raw *= 2
    if scenario == "longer":
        raw *= 4
    source = extra(
        [{"key": 1, "label": "private"}] if scenario == "key_type" else raw,
        project="other" if scenario == "project" else "p",
        key_kind="integer" if scenario == "key_type" else "string",
    )
    if scenario in {"duplicate", "missing", "key_type"}:
        relation = KeyJoin(columns=("label",), base_key="id", source_key="key")
    else:
        relation = RowAlignment(
            columns=("unknown",) if scenario == "unknown_column" else ("label",),
            length="reject" if scenario == "length" else "recycle",
        )
    inputs = ((source, relation),)
    if scenario == "collision":
        inputs *= 2
    with pytest.raises(DatasetError, match=f"^{code}$"):
        compose_dataset(
            BASE,
            inputs,
            dataset_id="combined",
            version=1,
            limits=DatasetLimits(max_bytes=10) if scenario == "size" else None,
        )
