"""Pinned parameter configuration used to open a reader for an allocated shard."""

from .allocation import RowReader
from .models import Allocation, Contract, DatasetRef, ReadPolicy
from .storage import DatasetVersionStore


class DatasetExecutionConfig(Contract):
    dataset_ref: DatasetRef
    read_policy: ReadPolicy = ReadPolicy()

    def open_reader(
        self, store: DatasetVersionStore, project_id: str, allocation: Allocation
    ) -> RowReader:
        dataset = store.read(project_id, self.dataset_ref)
        return RowReader(dataset, allocation, self.read_policy)
