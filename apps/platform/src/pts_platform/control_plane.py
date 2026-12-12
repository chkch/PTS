"""ASGI control plane for project-scoped parameter assets and configuration."""

import hashlib
import os
import re
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import Field, TypeAdapter
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from pts_platform.datasets.execution import DatasetExecutionConfig
from pts_platform.datasets.models import ID, Contract, DatasetLimits, Digest
from pts_platform.datasets.parser import DatasetError
from pts_platform.datasets.storage import (
    DatasetStore,
    DatasetVersionStore,
    PostgresDatasetVersionStore,
)
from pts_platform.datasets.upload import dataset_upload_router
from pts_platform.http_spec.models import strict_json

_BEARER = HTTPBearer(auto_error=False)
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
_MAX_CONFIG_BYTES = 8 * 1024
_CONFIG_ERRORS = {
    "PERMISSION_DENIED": 403,
    "DATASET_VERSION_NOT_FOUND": 404,
    "DATASET_REF_MISMATCH": 409,
    "DATASET_VERSION_CORRUPT": 500,
}


class ProjectWriter(Contract):
    token_sha256: Digest = Field(repr=False)
    projects: Annotated[tuple[ID, ...], Field(min_length=1)]


def create_control_plane(
    store: DatasetStore,
    writers: tuple[ProjectWriter, ...],
    *,
    limits: DatasetLimits | None = None,
) -> FastAPI:
    """Mount parameter endpoints with operator-provisioned project write grants."""
    projects_by_token = {writer.token_sha256: frozenset(writer.projects) for writer in writers}
    if len(projects_by_token) != len(writers):
        raise ValueError("duplicate service account credential")

    async def authorize_write(
        project_id: str,
        request: Request,
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_BEARER)],
    ) -> str:
        projects = None
        if (
            credentials is not None
            and len(request.headers.getlist("authorization")) == 1
            and _TOKEN.fullmatch(credentials.credentials)
        ):
            digest = hashlib.sha256(credentials.credentials.encode("ascii")).hexdigest()
            projects = projects_by_token.get(digest)
        if projects is None:
            raise HTTPException(
                401,
                detail={"code": "AUTHENTICATION_REQUIRED"},
                headers={"WWW-Authenticate": "Bearer"},
            )
        if project_id not in projects:
            raise HTTPException(403, detail={"code": "PERMISSION_DENIED"})
        return project_id

    app = FastAPI(title="PTS Control Plane")
    app.include_router(
        dataset_upload_router(store, authorize_write, limits=limits), prefix="/api/v1"
    )

    @app.post(
        "/api/v1/projects/{project_id}/dataset-execution-config",
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {
                    "application/json": {
                        "schema": {"$ref": "#/components/schemas/DatasetExecutionConfig"}
                    }
                },
            }
        },
    )
    async def execution_config(
        request: Request,
        authorized_project: Annotated[str, Depends(authorize_write)],
    ) -> DatasetExecutionConfig:
        content_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
        if content_type != "application/json":
            raise HTTPException(415, detail={"code": "DATASET_EXECUTION_CONFIG_FORMAT_UNSUPPORTED"})
        if request.headers.get("content-encoding", "identity").strip().lower() != "identity":
            raise HTTPException(415, detail={"code": "DATASET_ENCODING_UNSUPPORTED"})
        body = bytearray()
        try:
            async for chunk in request.stream():
                if len(body) + len(chunk) > _MAX_CONFIG_BYTES:
                    raise HTTPException(
                        413, detail={"code": "DATASET_EXECUTION_CONFIG_LIMIT_EXCEEDED"}
                    )
                body.extend(chunk)
        except ClientDisconnect:
            raise HTTPException(
                400, detail={"code": "DATASET_EXECUTION_CONFIG_INTERRUPTED"}
            ) from None
        try:
            config = DatasetExecutionConfig.model_validate(strict_json(body.decode("utf-8")))
        except (ValueError, RecursionError):
            raise HTTPException(422, detail={"code": "DATASET_EXECUTION_CONFIG_INVALID"}) from None

        try:
            await run_in_threadpool(store.read, authorized_project, config.dataset_ref)
        except DatasetError as exc:
            code = exc.code if exc.code in _CONFIG_ERRORS else "DATASET_VERSION_CORRUPT"
            raise HTTPException(_CONFIG_ERRORS[code], detail={"code": code}) from None
        return config

    return app


def app_from_environment() -> FastAPI:
    """ASGI factory using an operator-owned grant file and a configured dataset store."""
    grants = Path(os.environ["PTS_PROJECT_WRITERS_FILE"]).read_bytes()
    writers = TypeAdapter(tuple[ProjectWriter, ...]).validate_json(grants)
    sqlite_path = os.getenv("PTS_DATASET_DB", "")
    postgres_dsn = os.getenv("PTS_DATASET_POSTGRES_DSN", "")
    if bool(sqlite_path) == bool(postgres_dsn):
        raise ValueError("configure exactly one of PTS_DATASET_DB or PTS_DATASET_POSTGRES_DSN")
    store: DatasetStore
    if postgres_dsn:
        store = PostgresDatasetVersionStore(postgres_dsn)
    else:
        store = DatasetVersionStore(Path(sqlite_path))
    return create_control_plane(store, writers)
