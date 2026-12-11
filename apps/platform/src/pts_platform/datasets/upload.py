"""HTTP boundary for publishing immutable parameter-file versions."""

import json
from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from .models import DatasetDefinition, DatasetLimits, DatasetMetadata
from .parser import DatasetError
from .storage import DatasetVersionStore

_FORMATS = {"text/csv": "csv", "application/x-ndjson": "jsonl"}
_MAX_SCHEMA_BYTES = 32 * 1024


def dataset_upload_router(
    store: DatasetVersionStore,
    authorize_write: Callable[..., str | None | Awaitable[str | None]],
    *,
    limits: DatasetLimits | None = None,
) -> APIRouter:
    """Mount with a trusted, fail-closed project write authorization dependency."""
    router = APIRouter()
    limits = limits or DatasetLimits()

    @router.put("/projects/{project_id}/datasets/{dataset_id}/versions/{version}")
    async def upload(
        project_id: str,
        dataset_id: str,
        version: str,
        request: Request,
        authorized_project: Annotated[str | None, Depends(authorize_write)],
    ) -> DatasetMetadata:
        if authorized_project != project_id:
            raise HTTPException(403, detail={"code": "PERMISSION_DENIED"})

        content_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
        file_format = _FORMATS.get(content_type)
        if file_format is None:
            raise HTTPException(415, detail={"code": "DATASET_FORMAT_UNSUPPORTED"})
        if request.headers.get("content-encoding", "identity").strip().lower() != "identity":
            raise HTTPException(415, detail={"code": "DATASET_ENCODING_UNSUPPORTED"})

        schema = request.headers.get("x-dataset-columns", "")
        try:
            if len(schema) > _MAX_SCHEMA_BYTES or not (version.isascii() and version.isdecimal()):
                raise ValueError
            definition = DatasetDefinition(
                project_id=project_id,
                dataset_id=dataset_id,
                version=int(version),
                format=file_format,
                columns=json.loads(schema),
            )
        except (ValueError, RecursionError):
            raise HTTPException(422, detail={"code": "DATASET_DEFINITION_INVALID"}) from None

        content = bytearray()
        try:
            async for chunk in request.stream():
                if len(content) + len(chunk) > limits.max_bytes:
                    raise HTTPException(413, detail={"code": "DATASET_LIMIT_EXCEEDED"})
                content.extend(chunk)
        except ClientDisconnect:
            raise HTTPException(400, detail={"code": "DATASET_UPLOAD_INTERRUPTED"}) from None

        try:
            return await run_in_threadpool(
                store.upload, authorized_project, definition, bytes(content), limits
            )
        except DatasetError as exc:
            detail: dict[str, str | int] = {"code": exc.code}
            if exc.row_number is not None:
                detail["row_number"] = exc.row_number
            if exc.column is not None:
                detail["column"] = exc.column
            status = 409 if exc.code == "DATASET_VERSION_CONFLICT" else 422
            raise HTTPException(status, detail=detail) from None

    return router
