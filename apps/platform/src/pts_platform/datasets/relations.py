"""Compose parameter files before allocating or consuming any rows."""

import json
from collections.abc import Iterator
from typing import Annotated, Literal

from pydantic import Field, model_validator

from .models import (
    Column,
    Contract,
    DatasetDefinition,
    DatasetLimits,
    Name,
    ParsedDataset,
    Scalar,
)
from .parser import DatasetError, parse_dataset


class Relation(Contract):
    columns: Annotated[tuple[Name, ...], Field(min_length=1, max_length=128)]

    @model_validator(mode="after")
    def unique_columns(self):
        if len(set(self.columns)) != len(self.columns):
            raise ValueError("DATASET_RELATION_COLUMN_CONFLICT")
        return self


class RowAlignment(Relation):
    length: Literal["reject", "recycle"] = "reject"


class KeyJoin(Relation):
    base_key: Name
    source_key: Name
    duplicate: Literal["reject", "first", "last"] = "reject"
    missing: Literal["reject", "null"] = "reject"


def _column_index(columns: tuple[Column, ...], name: str) -> int:
    for index, column in enumerate(columns):
        if column.name == name:
            return index
    raise DatasetError("DATASET_RELATION_COLUMN_UNKNOWN", column=name)


def _aligned_rows(
    base: ParsedDataset, source: ParsedDataset, alignment: RowAlignment
) -> Iterator[tuple[Scalar, ...]]:
    base_count, source_count = len(base.rows), len(source.rows)
    if source_count > base_count or (source_count < base_count and alignment.length == "reject"):
        raise DatasetError("DATASET_LENGTH_MISMATCH")
    for index in range(base_count):
        yield source.rows[index % source_count]


def _joined_rows(
    base: ParsedDataset, source: ParsedDataset, join: KeyJoin
) -> Iterator[tuple[Scalar, ...]]:
    base_key = _column_index(base.metadata.columns, join.base_key)
    source_key = _column_index(source.metadata.columns, join.source_key)
    if base.metadata.columns[base_key].kind != source.metadata.columns[source_key].kind:
        raise DatasetError("DATASET_JOIN_KEY_TYPE", column=join.source_key)

    lookup = {}
    for row_number, row in enumerate(source.rows, start=1):
        key = row[source_key]
        if key is None:
            continue
        if key in lookup:
            if join.duplicate == "reject":
                raise DatasetError("DATASET_JOIN_DUPLICATE", row_number, join.source_key)
            if join.duplicate == "first":
                continue
        lookup[key] = row

    null_row = (None,) * len(source.metadata.columns)
    for row_number, row in enumerate(base.rows, start=1):
        matched = lookup.get(row[base_key])
        if matched is None:
            if join.missing == "reject":
                raise DatasetError("DATASET_JOIN_MISSING", row_number, join.base_key)
            matched = null_row
        yield matched


def compose_dataset(
    base: ParsedDataset,
    inputs: tuple[tuple[ParsedDataset, RowAlignment | KeyJoin], ...],
    *,
    dataset_id: str,
    version: int,
    limits: DatasetLimits | None = None,
) -> ParsedDataset:
    """Materialize a bounded JSONL dataset with one result row per base row."""
    dataset, _ = compose_with_content(
        base, inputs, dataset_id=dataset_id, version=version, limits=limits
    )
    return dataset


def compose_with_content(
    base: ParsedDataset,
    inputs: tuple[tuple[ParsedDataset, RowAlignment | KeyJoin], ...],
    *,
    dataset_id: str,
    version: int,
    limits: DatasetLimits | None = None,
) -> tuple[ParsedDataset, bytes]:
    """Materialize a bounded JSONL dataset with one result row per base row."""
    limits = limits or DatasetLimits()
    project = base.metadata.ref.project_id
    if not inputs:
        raise DatasetError("DATASET_RELATION_REQUIRED")
    if any(source.metadata.ref.project_id != project for source, _ in inputs):
        raise DatasetError("PERMISSION_DENIED")
    width = len(base.metadata.columns) + sum(len(relation.columns) for _, relation in inputs)
    if len(base.rows) > limits.max_rows or width > limits.max_columns:
        raise DatasetError("DATASET_LIMIT_EXCEEDED")

    columns = list(base.metadata.columns)
    names = {column.name for column in columns}
    projections = []
    for source, relation in inputs:
        positions = tuple(_column_index(source.metadata.columns, name) for name in relation.columns)
        for position in positions:
            column = source.metadata.columns[position]
            if column.name in names:
                raise DatasetError("DATASET_RELATION_COLUMN_CONFLICT", column=column.name)
            names.add(column.name)
            if isinstance(relation, KeyJoin) and relation.missing == "null":
                column = column.model_copy(update={"nullable": True})
            columns.append(column)
        rows = (
            _joined_rows(base, source, relation)
            if isinstance(relation, KeyJoin)
            else _aligned_rows(base, source, relation)
        )
        projections.append((positions, rows))

    definition = DatasetDefinition(
        project_id=project,
        dataset_id=dataset_id,
        version=version,
        format="jsonl",
        columns=tuple(columns),
    )
    ordered_names = tuple(column.name for column in columns)
    content = bytearray()
    for row_number, base_row in enumerate(base.rows, start=1):
        values = list(base_row)
        for positions, rows in projections:
            row = next(rows)
            values.extend(row[position] for position in positions)
        record = dict(zip(ordered_names, values, strict=True))
        try:
            line = json.dumps(record, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        except UnicodeError:
            raise DatasetError("DATASET_ENCODING_INVALID", row_number) from None
        if len(content) + len(line) + 1 > limits.max_bytes:
            raise DatasetError("DATASET_LIMIT_EXCEEDED", row_number)
        content.extend(line)
        content.append(10)

    raw = bytes(content)
    return parse_dataset(raw, definition, limits), raw
