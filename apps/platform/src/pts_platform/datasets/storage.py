"""Project-scoped persistence for validated parameter file versions."""

from pathlib import Path

from pydantic import ValidationError

from pts_platform.version_storage import (
    PostgresVersionRows,
    SQLiteVersionRows,
    VersionRows,
    VersionTable,
)

from .models import DatasetDefinition, DatasetLimits, DatasetMetadata, DatasetRef, ParsedDataset
from .parser import DatasetError, parse_dataset
from .relations import KeyJoin, RowAlignment, _materialize_dataset


class DatasetStore:
    """Publish and resolve immutable project-scoped parameter files."""

    def __init__(self, rows: VersionRows):
        self._rows = rows

    def upload(
        self,
        project_id: str,
        definition: DatasetDefinition,
        content: bytes,
        limits: DatasetLimits | None = None,
    ) -> DatasetMetadata:
        """Validate a complete upload and publish its immutable version."""
        self._check_project(project_id, definition.project_id)
        metadata = parse_dataset(content, definition, limits).metadata
        key = self._key(metadata.ref.project_id, metadata.ref.dataset_id, metadata.ref.version)
        stored = (metadata.model_dump_json(), content)
        existing = self._rows.insert(key, stored)
        if existing is not None and existing != stored:
            raise DatasetError("DATASET_VERSION_CONFLICT")
        return metadata

    def metadata(self, project_id: str, dataset_id: str, version: int) -> DatasetMetadata:
        return self._lookup(project_id, dataset_id, version, include_content=False)[0]

    def read(self, project_id: str, ref: DatasetRef) -> ParsedDataset:
        """Resolve a pinned reference and verify the stored file before returning rows."""
        self._check_project(project_id, ref.project_id)
        metadata, content = self._lookup(project_id, ref.dataset_id, ref.version)
        if metadata.ref != ref:
            raise DatasetError("DATASET_REF_MISMATCH")
        definition = DatasetDefinition(
            project_id=ref.project_id,
            dataset_id=ref.dataset_id,
            version=ref.version,
            format=metadata.format,
            columns=metadata.columns,
        )
        try:
            parsed = parse_dataset(content, definition)
        except DatasetError:
            raise DatasetError("DATASET_VERSION_CORRUPT") from None
        if parsed.metadata != metadata:
            raise DatasetError("DATASET_VERSION_CORRUPT")
        return parsed

    def compose(
        self,
        project_id: str,
        base_ref: DatasetRef,
        inputs: tuple[tuple[DatasetRef, RowAlignment | KeyJoin], ...],
        *,
        dataset_id: str,
        version: int,
        limits: DatasetLimits | None = None,
    ) -> DatasetMetadata:
        """Resolve source versions and publish the materialized JSONL."""
        limits = limits or DatasetLimits()
        base = self.read(project_id, base_ref)
        width = len(base.metadata.columns) + sum(len(relation.columns) for _, relation in inputs)
        if len(base.rows) > limits.max_rows or width > limits.max_columns:
            raise DatasetError("DATASET_LIMIT_EXCEEDED")
        sources = tuple((self.read(project_id, ref), relation) for ref, relation in inputs)
        content, definition = _materialize_dataset(
            base, sources, dataset_id=dataset_id, version=version, limits=limits
        )
        return self.upload(project_id, definition, content, limits)

    def _lookup(
        self, project_id: str, dataset_id: str, version: int, *, include_content: bool = True
    ) -> tuple[DatasetMetadata, bytes]:
        row = self._rows.select(self._key(project_id, dataset_id, version), include_content)
        if row is None:
            raise DatasetError("DATASET_VERSION_NOT_FOUND")
        try:
            metadata = DatasetMetadata.model_validate_json(row[0])
        except ValidationError:
            raise DatasetError("DATASET_VERSION_CORRUPT") from None
        ref = metadata.ref
        if (ref.project_id, ref.dataset_id, ref.version) != (project_id, dataset_id, version):
            raise DatasetError("DATASET_VERSION_CORRUPT")
        return metadata, row[1]

    @staticmethod
    def _check_project(project_id: str, owner_project_id: str) -> None:
        if project_id != owner_project_id:
            raise DatasetError("PERMISSION_DENIED")

    @staticmethod
    def _key(project_id: str, dataset_id: str, version: int) -> tuple[str, str, str]:
        # Versions can exceed the databases' native integer ranges.
        return project_id, dataset_id, str(version)


class DatasetVersionStore(DatasetStore):
    """Store bounded files in a SQLite database in a private directory."""

    def __init__(self, path: Path):
        super().__init__(SQLiteVersionRows(path, VersionTable.DATASET))


class PostgresDatasetVersionStore(DatasetStore):
    """Share parameter files across replicas using an Alembic-managed database."""

    def __init__(self, dsn: str):
        super().__init__(PostgresVersionRows(dsn, VersionTable.DATASET))
