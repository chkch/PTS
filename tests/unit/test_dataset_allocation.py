"""S003-A D04/D05: deterministic unique intervals and bounded local consumption."""

import pytest
from pts_platform.datasets.allocation import RowReader, plan_unique
from pts_platform.datasets.models import Allocation, ReadPolicy, ShardDemand
from pts_platform.datasets.parser import parse_dataset
from pydantic import ValidationError
from test_dataset_parser import definition


def dataset():
    return parse_dataset(b"account,quantity\na,1\nb,2\nc,3\nd,4\ne,5\nf,6\n", definition())


def demands(**counts):
    return tuple(ShardDemand(shard_id=key, row_count=value) for key, value in counts.items())


def plan(**changes):
    kwargs = (
        dict(
            metadata=dataset().metadata, project_id="p1", run_id="run1", demands=demands(s2=2, s1=2)
        )
        | changes
    )
    return plan_unique(**kwargs)


def test_plan_sorted_global_ranges_are_deterministic_and_disjoint():
    first = plan()
    assert [(a.shard_id, a.start_row, a.end_row) for a in first.allocations] == [
        ("s1", 0, 2),
        ("s2", 2, 4),
    ]
    assert first.next_cursor == 4
    assert first == plan(demands=demands(s1=2, s2=2))
    assert all(
        a.run_id == "run1" and a.dataset_ref == dataset().metadata.ref for a in first.allocations
    )
    covered = [i for a in first.allocations for i in range(a.start_row, a.end_row)]
    assert len(covered) == len(set(covered))


def test_plan_continues_cursor_without_reusing_prior_rows():
    first = plan()
    second = plan(start_row=first.next_cursor, demands=demands(s3=2))
    assert [(a.start_row, a.end_row) for a in second.allocations] == [(4, 6)]
    assert second.next_cursor == 6


@pytest.mark.parametrize(
    "changes,code",
    [
        ({"start_row": 4}, "DATASET_EXHAUSTED"),
        ({"start_row": 7}, "DATASET_EXHAUSTED"),
        ({"start_row": -1}, "DATASET_CURSOR_INVALID"),
        ({"start_row": True}, "DATASET_CURSOR_INVALID"),
        ({"start_row": "0"}, "DATASET_CURSOR_INVALID"),
        ({"demands": ()}, "DATASET_ALLOCATION_INVALID"),
        ({"demands": demands(s1=1) * 2}, "DATASET_ALLOCATION_INVALID"),
        ({"project_id": "other-project"}, "PERMISSION_DENIED"),
    ],
)
def test_plan_invalid_or_insufficient_request_is_rejected(changes, code):
    with pytest.raises(ValueError, match=code):
        plan(**changes)


def test_plan_is_pure_and_does_not_pretend_to_persist_reservations():
    parsed = dataset()
    before = parsed.model_dump_json()
    assert plan(metadata=parsed.metadata) == plan(metadata=parsed.metadata)
    assert parsed.model_dump_json() == before
    assert parsed.rows[0] == ("a", 1)


def test_reader_reads_only_own_range_with_global_index_and_fresh_variables():
    parsed = dataset()
    allocation = plan().allocations[1]
    reader = RowReader(parsed, allocation)
    first, second = reader.next_row(), reader.next_row()
    assert (first.row_index, second.row_index) == (2, 3)
    assert first.as_variables() == {"account": "c", "quantity": 3}
    changed = first.as_variables()
    changed["account"] = "tampered"
    assert first.as_variables()["account"] == "c"
    assert "account" not in repr(first)
    with pytest.raises(ValueError, match="DATASET_EXHAUSTED"):
        reader.next_row()


@pytest.mark.parametrize("action", ["stop_chain", "stop_run"])
def test_reader_exhaustion_exposes_requested_action_without_data(action):
    reader = RowReader(
        dataset(), plan(demands=demands(s1=1)).allocations[0], ReadPolicy(exhaustion=action)
    )
    reader.next_row()
    for _ in range(2):
        with pytest.raises(ValueError, match="DATASET_EXHAUSTED") as error:
            reader.next_row()
        assert error.value.action == action


def test_reader_unique_cannot_recycle_even_if_requested():
    with pytest.raises(ValidationError, match="UNIQUE_RECYCLE_FORBIDDEN"):
        ReadPolicy(mode="unique", exhaustion="recycle")


def test_reader_reusable_recycle_stays_inside_its_range():
    reader = RowReader(
        dataset(),
        plan(demands=demands(s1=2), start_row=2).allocations[0],
        ReadPolicy(mode="reusable", exhaustion="recycle"),
    )
    assert [reader.next_row().row_index for _ in range(5)] == [2, 3, 2, 3, 2]


@pytest.mark.parametrize("change", ["ref", "range"])
def test_reader_rejects_wrong_version_or_out_of_bounds_range(change):
    parsed = dataset()
    payload = plan().allocations[0].model_dump(mode="json")
    if change == "ref":
        payload["dataset_ref"]["version"] = 2
    else:
        payload["end_row"] = 7
    with pytest.raises(ValueError, match="DATASET_ALLOCATION_MISMATCH"):
        RowReader(parsed, Allocation.model_validate(payload))


@pytest.mark.parametrize("count", [0, -1, True, 1.5, "2"])
def test_plan_invalid_counts_fail_schema(count):
    with pytest.raises(ValidationError):
        ShardDemand(shard_id="s1", row_count=count)
