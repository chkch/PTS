"""Boundary regressions for declared cell limits and deserialized range contracts."""

import pytest
from pts_platform.datasets.models import AllocationPlan, DatasetLimits, ParsedDataset
from pts_platform.datasets.parser import parse_dataset
from pydantic import ValidationError
from test_dataset_allocation import dataset, plan
from test_dataset_parser import definition


@pytest.mark.parametrize(
    "kind,value", [("integer", "123"), ("number", "123.5"), ("boolean", "true")]
)
def test_limit_json_scalar_cells_are_bounded_too(kind, value):
    with pytest.raises(ValueError, match="DATASET_LIMIT_EXCEEDED"):
        parse_dataset(
            ('{"v":' + value + "}").encode(),
            definition("jsonl", [{"name": "v", "kind": kind}]),
            DatasetLimits(max_cell_bytes=2),
        )


def test_limit_measures_utf8_bytes_not_characters():
    with pytest.raises(ValueError, match="DATASET_LIMIT_EXCEEDED"):
        parse_dataset(
            "v\n你好\n".encode(),
            definition(columns=[{"name": "v"}]),
            DatasetLimits(max_cell_bytes=5),
        )


def test_invalid_json_unicode_surrogate_has_safe_error():
    with pytest.raises(ValueError, match="DATASET_ENCODING_INVALID") as error:
        parse_dataset(b'{"v":"\\ud800"}', definition("jsonl", [{"name": "v"}]))
    assert "\\ud800" not in str(error.value)


@pytest.mark.parametrize("change", ["count", "width", "type", "null"])
def test_invalid_reconstituted_dataset_cannot_bypass_structural_contract(change):
    original = dataset()
    payload = {"metadata": original.metadata.model_dump(mode="json"), "rows": original.rows}
    if change == "count":
        payload["metadata"]["row_count"] = 1
    elif change == "width":
        payload["rows"] = (("a",),) * 6
    elif change == "type":
        payload["rows"] = (("a", "not-an-int"),) * 6
    else:
        payload["rows"] = ((None, 1),) * 6
    with pytest.raises(ValidationError):
        ParsedDataset.model_validate(payload)


@pytest.mark.parametrize("change", ["overlap", "gap", "cursor", "duplicate", "run", "version"])
def test_plan_reconstituted_invalid_range_ledger_is_rejected(change):
    payload = plan().model_dump(mode="json")
    if change == "overlap":
        payload["allocations"][1]["start_row"] = 1
    elif change == "gap":
        payload["allocations"][1]["start_row"] = 3
    elif change == "cursor":
        payload["next_cursor"] = 3
    elif change == "duplicate":
        payload["allocations"][1]["shard_id"] = "s1"
    elif change == "run":
        payload["allocations"][1]["run_id"] = "other-run"
    else:
        payload["allocations"][1]["dataset_ref"]["version"] = 2
    with pytest.raises(ValidationError):
        AllocationPlan.model_validate(payload)
