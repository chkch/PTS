"""S003-A D01/D02: parsing and boundary contracts."""

import hashlib

import pytest
from pts_platform.datasets.models import DatasetDefinition, DatasetLimits
from pts_platform.datasets.parser import parse_dataset
from pydantic import ValidationError


def definition(format="csv", columns=None, **changes):
    return DatasetDefinition.model_validate(
        dict(
            project_id="p1",
            dataset_id="accounts",
            version=1,
            format=format,
            columns=columns
            or [
                {"name": "account", "kind": "string"},
                {"name": "quantity", "kind": "integer", "sensitive": False},
            ],
        )
        | changes
    )


def test_parse_csv_bom_and_types_with_exact_original_digest():
    raw = b"\xef\xbb\xbfaccount,quantity\r\nalice,3\r\n"
    result = parse_dataset(raw, definition())
    assert result.rows == (("alice", 3),)
    assert result.metadata.ref.content_sha256 == hashlib.sha256(raw).hexdigest()
    assert result.metadata.size_bytes == len(raw)
    assert result.metadata.row_count == 1


def test_parse_csv_quotes_embedded_newline_and_escaped_quotes():
    result = parse_dataset(b'account,quantity\n"alice,\n""test""",3\n', definition())
    assert result.rows == (('alice,\n"test"', 3),)


def test_parse_jsonl_key_order_does_not_change_column_order():
    result = parse_dataset(
        b'{"quantity":3,"account":"alice"}\n{"account":"bob","quantity":4}\n', definition("jsonl")
    )
    assert result.rows == (("alice", 3), ("bob", 4))


@pytest.mark.parametrize(
    "format,raw",
    [
        ("csv", b"s,n,i,b\ntext,1.5,-2,true\n"),
        ("jsonl", b'{"s":"text","n":1.5,"i":-2,"b":true}\n'),
    ],
)
def test_parse_all_types_preserve_values(format, raw):
    columns = [
        dict(name=n, kind=k)
        for n, k in [("s", "string"), ("n", "number"), ("i", "integer"), ("b", "boolean")]
    ]
    result = parse_dataset(raw, definition(format, columns))
    assert result.rows == (("text", 1.5, -2, True),)
    assert type(result.rows[0][2]) is int
    assert type(result.rows[0][3]) is bool


@pytest.mark.parametrize(
    "format,raw", [("csv", b'v\n""\n'), ("jsonl", b'{"v":null}\n'), ("jsonl", b'{"v":""}\n')]
)
def test_parse_nullable_empty_values(format, raw):
    result = parse_dataset(
        raw, definition(format, [{"name": "v", "kind": "integer", "nullable": True}])
    )
    assert result.rows == ((None,),)


@pytest.mark.parametrize(
    "format,raw,code",
    [
        ("csv", b"", "DATASET_EMPTY"),
        ("csv", b"account,quantity\n", "DATASET_EMPTY"),
        ("csv", b"quantity,account\n3,alice\n", "DATASET_COLUMNS_INVALID"),
        ("csv", b"account,account\nalice,alice\n", "DATASET_COLUMNS_INVALID"),
        ("csv", b"account,quantity\nalice\n", "DATASET_ROW_WIDTH"),
        ("csv", b"account,quantity\nalice,3,extra\n", "DATASET_ROW_WIDTH"),
        ("csv", b"account,quantity\n\n", "DATASET_ROW_WIDTH"),
        ("csv", b"account,quantity\nalice,\n", "DATASET_NULL_NOT_ALLOWED"),
        ("csv", b'account,quantity\n"unterminated,3\n', "DATASET_CSV_INVALID"),
        ("jsonl", b'\xef\xbb\xbf{"account":"alice","quantity":3}', "DATASET_ENCODING_INVALID"),
        ("jsonl", b'{"account":"alice","quantity":3}\n\n', "DATASET_JSON_INVALID"),
        ("jsonl", b'{"account":"alice","quantity":3,"quantity":4}', "DATASET_JSON_INVALID"),
        ("jsonl", b'{"account":"alice"}', "DATASET_COLUMNS_INVALID"),
        ("jsonl", b'{"account":"alice","quantity":3,"extra":1}', "DATASET_COLUMNS_INVALID"),
        ("jsonl", b'["alice",3]', "DATASET_JSON_INVALID"),
        ("jsonl", b'{"account":"alice","quantity":"3"}', "DATASET_TYPE_INVALID"),
        ("jsonl", b'{"account":"alice","quantity":true}', "DATASET_TYPE_INVALID"),
        ("jsonl", b'{"account":"alice","quantity":3.0}', "DATASET_TYPE_INVALID"),
        ("jsonl", b'{"account":"alice","quantity":NaN}', "DATASET_JSON_INVALID"),
        ("csv", b"account,quantity\n\xff,3\n", "DATASET_ENCODING_INVALID"),
    ],
)
def test_invalid_file_is_rejected_without_echoing_content(format, raw, code):
    with pytest.raises(ValueError, match=code) as error:
        parse_dataset(raw, definition(format))
    assert "alice" not in str(error.value)
    assert "unterminated" not in str(error.value)


@pytest.mark.parametrize(
    "kind,text",
    [
        ("integer", "1.0"),
        ("integer", " 1"),
        ("integer", "01"),
        ("integer", "true"),
        ("number", "NaN"),
        ("number", "Infinity"),
        ("number", "1e999"),
        ("boolean", "1"),
        ("boolean", "TRUE"),
        ("boolean", "yes"),
    ],
)
def test_invalid_csv_numeric_and_boolean_formats(kind, text):
    with pytest.raises(ValueError, match="DATASET_TYPE_INVALID"):
        parse_dataset(
            ("v\n" + text + "\n").encode(), definition(columns=[{"name": "v", "kind": kind}])
        )


@pytest.mark.parametrize(
    "limits",
    [
        {"max_bytes": 20},
        {"max_rows": 1},
        {"max_columns": 1},
        {"max_cell_bytes": 4},
    ],
)
def test_limit_rejects_entire_dataset(limits):
    raw = b"account,quantity\nalice,3\nbobby,4\n"
    with pytest.raises(ValueError, match="DATASET_LIMIT_EXCEEDED"):
        parse_dataset(raw, definition(), DatasetLimits(**limits))


def test_limit_exact_boundaries_are_accepted():
    raw = b"account,quantity\nalice,3\n"
    limits = DatasetLimits(max_bytes=len(raw), max_rows=1, max_columns=2, max_cell_bytes=5)
    assert parse_dataset(raw, definition(), limits).rows == (("alice", 3),)


def test_metadata_distinguishes_schema_and_raw_byte_changes():
    raw = b"account,quantity\nalice,3\n"
    first = parse_dataset(raw, definition())
    other_schema = definition(columns=[{"name": "account"}, {"name": "quantity", "kind": "string"}])
    second = parse_dataset(raw, other_schema)
    assert first.metadata.ref.content_sha256 == second.metadata.ref.content_sha256
    assert first.metadata.ref.schema_sha256 != second.metadata.ref.schema_sha256
    assert (
        first.metadata.ref.content_sha256
        != parse_dataset(raw.replace(b"\n", b"\r\n"), definition()).metadata.ref.content_sha256
    )


@pytest.mark.parametrize("columns", [[], [{"name": "bad-name"}], [{"name": "x"}, {"name": "x"}]])
def test_invalid_schema_columns(columns):
    with pytest.raises(ValidationError):
        DatasetDefinition.model_validate(
            dict(project_id="p1", dataset_id="d1", version=1, format="csv", columns=columns)
        )


@pytest.mark.parametrize(
    "changes", [{"version": True}, {"version": 0}, {"format": "json"}, {"extra": 1}]
)
def test_invalid_schema_definition(changes):
    with pytest.raises(ValidationError):
        definition(**changes)
