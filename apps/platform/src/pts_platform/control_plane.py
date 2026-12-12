"""ASGI control plane for project-scoped parameter assets and configuration."""

import hashlib
import os
import re
from pathlib import Path
from typing import Annotated, Literal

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


ProjectRole = Literal["editor", "operator", "viewer"]


class ProjectMember(Contract):
    member_id: ID
    token_sha256: Digest = Field(repr=False)
    project_roles: Annotated[dict[ID, ProjectRole], Field(min_length=1)]


def create_control_plane(
    store: DatasetStore,
    writers: tuple[ProjectWriter, ...],
    *,
    limits: DatasetLimits | None = None,
    members: tuple[ProjectMember, ...] = (),
) -> FastAPI:
    """Mount parameter endpoints with operator-provisioned project roles."""
    roles_by_token: dict[str, dict[str, ProjectRole]] = {
        writer.token_sha256: dict.fromkeys(writer.projects, "editor") for writer in writers
    }
    roles_by_token.update((member.token_sha256, member.project_roles.copy()) for member in members)
    if len(roles_by_token) != len(writers) + len(members):
        raise ValueError("duplicate project credential")
    if len({member.member_id for member in members}) != len(members):
        raise ValueError("duplicate project member ID")

    async def authenticate(
        request: Request,
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_BEARER)],
    ) -> dict[str, ProjectRole]:
        roles = None
        if (
            credentials is not None
            and len(request.headers.getlist("authorization")) == 1
            and _TOKEN.fullmatch(credentials.credentials)
        ):
            digest = hashlib.sha256(credentials.credentials.encode("ascii")).hexdigest()
            roles = roles_by_token.get(digest)
        if roles is None:
            raise HTTPException(
                401,
                detail={"code": "AUTHENTICATION_REQUIRED"},
                headers={"WWW-Authenticate": "Bearer"},
            )
        return roles

    def require_role(*allowed_roles: ProjectRole):
        async def authorize(
            project_id: str, roles: Annotated[dict[str, ProjectRole], Depends(authenticate)]
        ) -> str:
            if roles.get(project_id) not in allowed_roles:
                raise HTTPException(403, detail={"code": "PERMISSION_DENIED"})
            return project_id

        return authorize

    authorize_upload = require_role("editor")
    authorize_config = require_role("editor", "operator")

    app = FastAPI(title="PTS Control Plane")
    app.include_router(
        dataset_upload_router(store, authorize_upload, limits=limits), prefix="/api/v1"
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
        authorized_project: Annotated[str, Depends(authorize_config)],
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
    """ASGI factory using operator-owned grants and a configured dataset store."""
    writers_file = os.getenv("PTS_PROJECT_WRITERS_FILE")
    members_file = os.getenv("PTS_PROJECT_MEMBERS_FILE")
    if not (writers_file or members_file):
        raise ValueError("configure PTS_PROJECT_WRITERS_FILE or PTS_PROJECT_MEMBERS_FILE")
    writers = ()
    if writers_file:
        writers = TypeAdapter(tuple[ProjectWriter, ...]).validate_json(
            Path(writers_file).read_bytes()
        )
    members = ()
    if members_file:
        members = TypeAdapter(tuple[ProjectMember, ...]).validate_python(
            strict_json(Path(members_file).read_text(encoding="utf-8"))
        )
    sqlite_path = os.getenv("PTS_DATASET_DB", "")
    postgres_dsn = os.getenv("PTS_DATASET_POSTGRES_DSN", "")
    if bool(sqlite_path) == bool(postgres_dsn):
        raise ValueError("configure exactly one of PTS_DATASET_DB or PTS_DATASET_POSTGRES_DSN")
    store: DatasetStore
    if postgres_dsn:
        store = PostgresDatasetVersionStore(postgres_dsn)
    else:
        store = DatasetVersionStore(Path(sqlite_path))
    return create_control_plane(store, writers, members=members)
