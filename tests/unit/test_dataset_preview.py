"""S003-A D03: privacy, bounded previews and immutable raw rows."""

import pytest
from pts_platform.datasets.models import DatasetLimits
from pts_platform.datasets.parser import parse_dataset
from pts_platform.datasets.preview import preview_dataset
from pydantic import ValidationError
from test_dataset_parser import definition


def dataset():
    raw = b"account,quantity\n" + b"".join(f"private-{i},{i}\n".encode() for i in range(7))
    return parse_dataset(raw, definition())


def test_preview_defaults_sensitive_and_limit_five_without_consuming_data():
    parsed = dataset()
    first = preview_dataset(parsed)
    assert len(first) == 5
    assert first[0] == {"account": "[REDACTED]", "quantity": 0}
    assert preview_dataset(parsed) == first
    assert parsed.rows[0] == ("private-0", 0)


def test_preview_explicit_limit_and_server_cap():
    assert len(preview_dataset(dataset(), limit=2)) == 2
    assert len(preview_dataset(dataset(), limits=DatasetLimits(max_preview_rows=2))) == 2
    with pytest.raises(ValueError, match="PREVIEW_LIMIT_EXCEEDED"):
        preview_dataset(dataset(), limit=3, limits=DatasetLimits(max_preview_rows=2))


@pytest.mark.parametrize("limit", [0, -1, True, "2", 2.5, 21])
def test_preview_invalid_limit_rejected(limit):
    with pytest.raises(ValueError, match="PREVIEW_LIMIT"):
        preview_dataset(dataset(), limit=limit)


@pytest.mark.parametrize(
    "name",
    ["password", "access_token", "api_key", "APIKEY", "clientSecret", "authorization", "cookie"],
)
def test_preview_known_secret_columns_stay_masked_even_if_flag_is_false(name):
    parsed = parse_dataset(
        f"{name}\nconfidential\n".encode(), definition(columns=[{"name": name, "sensitive": False}])
    )
    assert preview_dataset(parsed)[0][name] == "[REDACTED]"


def test_preview_returns_independent_copies():
    parsed = dataset()
    first = preview_dataset(parsed)
    first[0]["quantity"] = 999
    assert preview_dataset(parsed)[0]["quantity"] == 0
    assert parsed.rows[0][1] == 0


def test_privacy_raw_rows_are_frozen_and_excluded_from_repr_and_dump():
    parsed = dataset()
    for text in [repr(parsed), parsed.model_dump_json(), parsed.metadata.model_dump_json()]:
        assert "private-0" not in text
    assert "rows" not in parsed.model_dump()
    with pytest.raises(TypeError):
        parsed.rows[0][0] = "changed"
    with pytest.raises(ValidationError):
        parsed.metadata.columns[0].sensitive = False
