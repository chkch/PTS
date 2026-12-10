"""Limited, non-consuming, redacted parameter-file preview."""

import re

from .models import DatasetLimits, ParsedDataset
from .parser import DatasetError

SECRET_NAME = re.compile(r"password|passwd|secret|token|api_?key|authorization|cookie", re.I)


def preview_dataset(
    dataset: ParsedDataset,
    limit: int | None = None,
    limits: DatasetLimits | None = None,
) -> tuple[dict, ...]:
    limits = limits or DatasetLimits()
    if limit is None:
        limit = min(5, limits.max_preview_rows)
    if type(limit) is not int or limit < 1:
        raise DatasetError("PREVIEW_LIMIT_INVALID")
    if limit > limits.max_preview_rows:
        raise DatasetError("PREVIEW_LIMIT_EXCEEDED")
    return tuple(
        {
            column.name: "[REDACTED]"
            if column.sensitive or SECRET_NAME.search(column.name)
            else value
            for column, value in zip(dataset.metadata.columns, row, strict=True)
        }
        for row in dataset.rows[:limit]
    )
