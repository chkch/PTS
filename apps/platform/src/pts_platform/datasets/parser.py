"""Bounded parameter-file parsing, with no partial return or value-bearing errors."""

import csv
import hashlib
import io
import json
import math
import re

from .models import (
    DatasetDefinition,
    DatasetLimits,
    DatasetMetadata,
    DatasetRef,
    ParsedDataset,
    schema_digest,
)

INTEGER = re.compile(r"-?(?:0|[1-9][0-9]*)\Z")
NUMBER = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?\Z")


class DatasetError(ValueError):
    def __init__(self, code: str, row_number: int | None = None, column: str | None = None):
        super().__init__(code)
        self.code = code
        self.row_number = row_number
        self.column = column


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _reject_constant(_):
    raise ValueError("non-finite number")


def _cell(value, column, format, row, limits):
    def fail(code="DATASET_TYPE_INVALID"):
        raise DatasetError(code, row, column.name)

    if value is None or value == "":
        if not column.nullable:
            fail("DATASET_NULL_NOT_ALLOWED")
        return None
    if isinstance(value, str):
        try:
            length = len(value.encode("utf-8"))
        except UnicodeEncodeError:
            fail("DATASET_ENCODING_INVALID")
        if length > limits.max_cell_bytes:
            fail("DATASET_LIMIT_EXCEEDED")
    elif type(value) in {int, float, bool}:
        if len(json.dumps(value).encode()) > limits.max_cell_bytes:
            fail("DATASET_LIMIT_EXCEEDED")
    if format == "csv":
        try:
            if column.kind == "integer":
                if INTEGER.fullmatch(value) is None:
                    fail()
                return int(value)
            if column.kind == "number":
                if NUMBER.fullmatch(value) is None or not math.isfinite(float(value)):
                    fail()
                return float(value)
            if column.kind == "boolean":
                if value not in {"true", "false"}:
                    fail()
                return value == "true"
            return value
        except DatasetError:
            raise
        except (ValueError, OverflowError):
            fail()
    if column.kind == "string" and type(value) is str:
        return value
    if column.kind == "integer" and type(value) is int:
        return value
    if column.kind == "number" and type(value) in {int, float}:
        try:
            if math.isfinite(value):
                return value
        except OverflowError:
            pass
    if column.kind == "boolean" and type(value) is bool:
        return value
    fail()


def parse_dataset(
    content: bytes,
    definition: DatasetDefinition,
    limits: DatasetLimits | None = None,
) -> ParsedDataset:
    limits = limits or DatasetLimits()
    if not isinstance(content, bytes):
        raise DatasetError("DATASET_CONTENT_INVALID")
    if len(content) > limits.max_bytes or len(definition.columns) > limits.max_columns:
        raise DatasetError("DATASET_LIMIT_EXCEEDED")
    try:
        if definition.format == "jsonl" and content.startswith(b"\xef\xbb\xbf"):
            raise UnicodeError()
        text = content.decode("utf-8-sig" if definition.format == "csv" else "utf-8")
    except UnicodeError:
        raise DatasetError("DATASET_ENCODING_INVALID") from None
    if not text:
        raise DatasetError("DATASET_EMPTY")
    names = [column.name for column in definition.columns]
    rows = []
    if definition.format == "csv":
        reader = csv.reader(io.StringIO(text, newline=""), strict=True)
        try:
            if next(reader, None) != names:
                raise DatasetError("DATASET_COLUMNS_INVALID")
            for index, cells in enumerate(reader, start=1):
                if index > limits.max_rows:
                    raise DatasetError("DATASET_LIMIT_EXCEEDED", index)
                if len(cells) != len(names):
                    raise DatasetError("DATASET_ROW_WIDTH", index)
                rows.append(
                    tuple(
                        _cell(value, column, "csv", index, limits)
                        for value, column in zip(cells, definition.columns, strict=True)
                    )
                )
        except csv.Error:
            raise DatasetError("DATASET_CSV_INVALID") from None
    else:
        lines = text.split("\n")
        if lines[-1] == "":
            lines.pop()
        for index, line in enumerate(lines, start=1):
            if index > limits.max_rows:
                raise DatasetError("DATASET_LIMIT_EXCEEDED", index)
            try:
                record = json.loads(
                    line, object_pairs_hook=_unique_object, parse_constant=_reject_constant
                )
                if not isinstance(record, dict):
                    raise ValueError()
            except (ValueError, RecursionError):
                raise DatasetError("DATASET_JSON_INVALID", index) from None
            if set(record) != set(names):
                raise DatasetError("DATASET_COLUMNS_INVALID", index)
            rows.append(
                tuple(
                    _cell(record[column.name], column, "jsonl", index, limits)
                    for column in definition.columns
                )
            )
    if not rows:
        raise DatasetError("DATASET_EMPTY")
    ref = DatasetRef(
        project_id=definition.project_id,
        dataset_id=definition.dataset_id,
        version=definition.version,
        content_sha256=hashlib.sha256(content).hexdigest(),
        schema_sha256=schema_digest(definition.format, definition.columns),
    )
    return ParsedDataset(
        metadata=DatasetMetadata(
            ref=ref,
            format=definition.format,
            size_bytes=len(content),
            row_count=len(rows),
            columns=definition.columns,
        ),
        rows=tuple(rows),
    )
