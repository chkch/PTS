"""Pure interval planning and local consumption; never allocates a database lease."""

from dataclasses import dataclass, field

from .models import (
    Allocation,
    AllocationPlan,
    DatasetMetadata,
    ParsedDataset,
    ReadPolicy,
    ShardDemand,
)
from .parser import DatasetError


class DatasetExhausted(DatasetError):
    def __init__(self, action: str):
        super().__init__("DATASET_EXHAUSTED")
        self.action = action


def plan_unique(
    metadata: DatasetMetadata,
    project_id: str,
    run_id: str,
    demands: tuple[ShardDemand, ...],
    start_row: int = 0,
) -> AllocationPlan:
    """Use only a cursor read under the future PG allocation transaction lock."""
    if project_id != metadata.ref.project_id:
        raise DatasetError("PERMISSION_DENIED")
    if type(start_row) is not int or start_row < 0:
        raise DatasetError("DATASET_CURSOR_INVALID")
    ids = [demand.shard_id for demand in demands]
    if not ids or len(ids) != len(set(ids)):
        raise DatasetError("DATASET_ALLOCATION_INVALID")
    end = start_row + sum(demand.row_count for demand in demands)
    if end > metadata.row_count:
        raise DatasetExhausted("stop_run")
    cursor = start_row
    allocations = []
    for demand in sorted(demands, key=lambda item: item.shard_id):
        allocations.append(
            Allocation(
                run_id=run_id,
                shard_id=demand.shard_id,
                dataset_ref=metadata.ref,
                start_row=cursor,
                end_row=cursor + demand.row_count,
            )
        )
        cursor += demand.row_count
    return AllocationPlan(allocations=tuple(allocations), next_cursor=cursor)


@dataclass(frozen=True)
class RuntimeRow:
    row_index: int
    _columns: tuple[str, ...] = field(repr=False)
    _values: tuple = field(repr=False)

    def as_variables(self) -> dict:
        return dict(zip(self._columns, self._values, strict=True))


class RowReader:
    """One local sequential cursor; recreation is NOT a persisted recovery checkpoint."""

    def __init__(
        self,
        dataset: ParsedDataset,
        allocation: Allocation,
        policy: ReadPolicy | None = None,
    ):
        if (
            allocation.dataset_ref != dataset.metadata.ref
            or allocation.end_row > dataset.metadata.row_count
        ):
            raise DatasetError("DATASET_ALLOCATION_MISMATCH")
        self._dataset = dataset
        self._allocation = allocation
        self._policy = policy or ReadPolicy()
        self._cursor = allocation.start_row
        self._columns = tuple(column.name for column in dataset.metadata.columns)

    @property
    def dataset_ref(self):
        return self._allocation.dataset_ref

    @property
    def run_id(self):
        return self._allocation.run_id

    def next_row(self) -> RuntimeRow:
        if self._cursor == self._allocation.end_row:
            if self._policy.exhaustion == "recycle":
                self._cursor = self._allocation.start_row
            else:
                raise DatasetExhausted(self._policy.exhaustion)
        index = self._cursor
        self._cursor += 1
        return RuntimeRow(index, self._columns, self._dataset.rows[index])
