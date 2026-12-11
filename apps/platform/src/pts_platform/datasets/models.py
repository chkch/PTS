"""Immutable dataset contracts. Raw row values never appear in public dumps."""

import hashlib
import json
from typing import Annotated, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    StrictStr,
    model_validator,
)

ID = Annotated[StrictStr, Field(min_length=1, max_length=128, pattern=r"^\S+$")]
Name = Annotated[StrictStr, Field(max_length=128, pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")]
Positive = Annotated[StrictInt, Field(gt=0)]
Digest = Annotated[StrictStr, Field(pattern=r"^[0-9a-f]{64}$")]
Scalar = (
    StrictStr | StrictInt | Annotated[StrictFloat, Field(allow_inf_nan=False)] | StrictBool | None
)


class Contract(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, validate_default=True, hide_input_in_errors=True
    )


class Column(Contract):
    name: Name
    kind: Literal["string", "integer", "number", "boolean"] = "string"
    nullable: StrictBool = False
    sensitive: StrictBool = True


class DatasetDefinition(Contract):
    project_id: ID
    dataset_id: ID
    version: Positive
    format: Literal["csv", "jsonl"]
    columns: Annotated[tuple[Column, ...], Field(min_length=1, max_length=128)]

    @model_validator(mode="after")
    def unique_names(self) -> Self:
        names = [column.name for column in self.columns]
        if len(names) != len(set(names)):
            raise ValueError("duplicate column name")
        return self


class DatasetLimits(Contract):
    max_bytes: Annotated[Positive, Field(le=10 * 1024 * 1024)] = 10 * 1024 * 1024
    max_rows: Annotated[Positive, Field(le=100000)] = 100000
    max_columns: Annotated[Positive, Field(le=128)] = 128
    max_cell_bytes: Annotated[Positive, Field(le=65536)] = 65536
    max_preview_rows: Annotated[Positive, Field(le=20)] = 20


class DatasetRef(Contract):
    project_id: ID
    dataset_id: ID
    version: Positive
    content_sha256: Digest
    schema_sha256: Digest


class DatasetMetadata(Contract):
    ref: DatasetRef
    format: Literal["csv", "jsonl"]
    size_bytes: Annotated[Positive, Field(le=10 * 1024 * 1024)]
    row_count: Annotated[Positive, Field(le=100000)]
    columns: Annotated[tuple[Column, ...], Field(min_length=1, max_length=128)]

    @model_validator(mode="after")
    def consistent_schema(self) -> Self:
        names = [column.name for column in self.columns]
        if len(names) != len(set(names)) or self.ref.schema_sha256 != schema_digest(
            self.format, self.columns
        ):
            raise ValueError("DATASET_SCHEMA_MISMATCH")
        return self


def schema_digest(format: str, columns: tuple[Column, ...]) -> str:
    schema = {"format": format, "columns": [column.model_dump(mode="json") for column in columns]}
    return hashlib.sha256(
        json.dumps(schema, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


class ParsedDataset(Contract):
    metadata: DatasetMetadata
    rows: tuple[tuple[Scalar, ...], ...] = Field(repr=False, exclude=True)

    @model_validator(mode="after")
    def consistent_rows(self) -> Self:
        if len(self.rows) != self.metadata.row_count:
            raise ValueError("DATASET_ROWS_INVALID")
        kinds = {"string": {str}, "integer": {int}, "number": {int, float}, "boolean": {bool}}
        for row in self.rows:
            if len(row) != len(self.metadata.columns):
                raise ValueError("DATASET_ROWS_INVALID")
            for value, column in zip(row, self.metadata.columns, strict=True):
                if value is None:
                    valid = column.nullable
                else:
                    valid = value != "" and type(value) in kinds[column.kind]
                if not valid:
                    raise ValueError("DATASET_ROWS_INVALID")
        return self


class ShardDemand(Contract):
    shard_id: ID
    row_count: Positive


class Allocation(Contract):
    run_id: ID
    shard_id: ID
    dataset_ref: DatasetRef
    start_row: Annotated[StrictInt, Field(ge=0)]
    end_row: Positive

    @model_validator(mode="after")
    def positive_interval(self) -> Self:
        if self.end_row <= self.start_row:
            raise ValueError("invalid allocation interval")
        return self


class AllocationPlan(Contract):
    allocations: Annotated[tuple[Allocation, ...], Field(min_length=1)]
    next_cursor: Positive

    @model_validator(mode="after")
    def consistent_ranges(self) -> Self:
        first = self.allocations[0]
        cursor = first.start_row
        seen = set()
        for allocation in self.allocations:
            if (
                allocation.start_row != cursor
                or allocation.shard_id in seen
                or allocation.run_id != first.run_id
                or allocation.dataset_ref != first.dataset_ref
            ):
                raise ValueError("DATASET_ALLOCATION_INVALID")
            seen.add(allocation.shard_id)
            cursor = allocation.end_row
        if self.next_cursor != cursor:
            raise ValueError("DATASET_CURSOR_INVALID")
        return self


class ReadPolicy(Contract):
    mode: Literal["unique", "reusable"] = "unique"
    exhaustion: Literal["stop_chain", "stop_run", "recycle"] = "stop_run"

    order: Literal["sequential", "random"] = "sequential"
    seed: StrictInt | None = None

    @model_validator(mode="after")
    def valid_read_policy(self) -> Self:
        if self.mode == "unique" and self.exhaustion == "recycle":
            raise ValueError("UNIQUE_RECYCLE_FORBIDDEN")
        if self.seed is not None and self.order != "random":
            raise ValueError("DATASET_SEED_REQUIRES_RANDOM")
        return self
