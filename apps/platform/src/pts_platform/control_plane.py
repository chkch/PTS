"""ASGI control plane for project-scoped parameter assets and configuration."""

import hashlib
import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import Field, StrictStr, TypeAdapter
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect
from starlette.responses import JSONResponse

from pts_platform.datasets.execution import DatasetExecutionConfig
from pts_platform.datasets.models import ID, Contract, DatasetLimits, Digest
from pts_platform.datasets.parser import DatasetError
from pts_platform.datasets.storage import (
    DatasetStore,
    DatasetVersionStore,
    PostgresDatasetVersionStore,
)
from pts_platform.datasets.upload import dataset_upload_router
from pts_platform.execution_authorization import (
    ExecutionApproval,
    ExecutionAuthorization,
    ExecutionEnvironment,
)
from pts_platform.http_spec.assets import (
    HTTP_ASSET_VERSION,
    HttpDraftPublication,
    HttpDraftVersion,
    HttpDraftVersionError,
    HttpDraftVersionStore,
    HttpPublishedVersion,
    PublishedSnapshot,
)
from pts_platform.http_spec.browser import http_debug_browser, http_scenario_browser
from pts_platform.http_spec.debug import (
    HttpDebugError,
    HttpDebugFixture,
    HttpDebugResult,
    debug_http_request,
)
from pts_platform.http_spec.draft import (
    DraftError,
    HttpRequestDraft,
    parse_http_request_draft,
    validate_http_request_draft_edit,
)
from pts_platform.http_spec.models import OptionalExpectedHttpStatus, strict_json
from pts_platform.http_spec.scenarios import (
    HttpScenarioDraftVersion,
    HttpScenarioDraftVersionError,
    HttpScenarioDraftVersionStore,
    SerialHttpScenarioDraft,
    SerialHttpScenarioSnapshot,
    serial_execution_authorization,
    validate_serial_http_scenario,
)
from pts_platform.jobs import HttpRunService, HttpRunSubmission, JobError, install_job_schema
from pts_platform.leases import LeaseError
from pts_platform.leases.models import Id
from pts_platform.leases.plan import (
    DatasetExecutionAdmissionRequest,
    PublishedDatasetExecutionPlan,
    PublishedDatasetExecutionSelection,
)
from pts_platform.project_membership import (
    ExecutionAuditPage,
    ManagedRole,
    MemberGrant,
    MemberPage,
    MemberRoleChange,
    MembershipAuditPage,
    PostgresProjectMembership,
    ProjectMember,
    ProjectMembershipUnavailable,
    ProjectRole,
    read_project_members,
)
from pts_platform.version_storage import PostgresVersionRows, SQLiteVersionRows, VersionTable

_BEARER = HTTPBearer(auto_error=False)
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
_MAX_CONFIG_BYTES = 8 * 1024
_MAX_ROLE_BYTES = 1024
_MAX_EXECUTION_BYTES = 12 * 1024
_MAX_ADMISSION_BYTES = 64 * 1024
_MAX_SCENARIO_ADMISSION_BYTES = 1024
_MAX_DRAFT_BYTES = 64 * 1024
_MAX_SCENARIO_DRAFT_BYTES = 64 * 1024
_MAX_PUBLICATION_BYTES = 1024
_DRAFT_ASSET_ID = TypeAdapter(ID)
_HTTP_VERSION_ERRORS = {
    "HTTP_REQUEST_DRAFT_INVALID": 422,
    "HTTP_REQUEST_DRAFT_PUBLICATION_INVALID": 422,
    "HTTP_REQUEST_DRAFT_PUBLICATION_NOT_FOUND": 404,
    "HTTP_REQUEST_DRAFT_VERSION_NOT_FOUND": 404,
    "HTTP_REQUEST_DRAFT_VERSION_CONFLICT": 409,
    "HTTP_REQUEST_DRAFT_REF_MISMATCH": 409,
    "HTTP_REQUEST_DRAFT_VERSION_CORRUPT": 500,
    "HTTP_REQUEST_DRAFT_STORAGE_UNAVAILABLE": 503,
    "HTTP_SCENARIO_DRAFT_INVALID": 422,
    "HTTP_SCENARIO_DRAFT_VERSION_NOT_FOUND": 404,
    "HTTP_SCENARIO_DRAFT_VERSION_CONFLICT": 409,
    "HTTP_SCENARIO_DRAFT_REF_MISMATCH": 409,
    "HTTP_SCENARIO_DRAFT_VERSION_CORRUPT": 500,
    "HTTP_SCENARIO_DRAFT_STORAGE_UNAVAILABLE": 503,
    "HTTP_SCENARIO_SYNTHETIC_BEARER_OFFLINE_ONLY": 403,
}
_CONFIG_ERRORS = {
    "PERMISSION_DENIED": 403,
    "DATASET_VERSION_NOT_FOUND": 404,
    "DATASET_REF_MISMATCH": 409,
    "DATASET_VERSION_CORRUPT": 500,
}


class ProjectWriter(Contract):
    token_sha256: Digest = Field(repr=False)
    projects: Annotated[tuple[ID, ...], Field(min_length=1)]


class SerialScenarioAdmissionRequest(Contract):
    environment: ExecutionEnvironment
    content_sha256: Digest
    snapshot_digest: Digest


class HttpDraftImport(Contract):
    request_id: ID
    source: StrictStr


class HttpDebugSubmission(HttpDraftImport):
    expected_status: OptionalExpectedHttpStatus = Field(default=None, validate_default=False)


def create_control_plane(
    store: DatasetStore,
    writers: tuple[ProjectWriter, ...],
    *,
    limits: DatasetLimits | None = None,
    members: tuple[ProjectMember, ...] = (),
    membership: PostgresProjectMembership | None = None,
    execution_approvals: tuple[ExecutionApproval, ...] = (),
    debug_fixtures: tuple[HttpDebugFixture, ...] = (),
    draft_versions: HttpDraftVersionStore | None = None,
    scenario_versions: HttpScenarioDraftVersionStore | None = None,
    member_source: Callable[[], tuple[ProjectMember, ...]] | None = None,
    durable_approvals: bool = False,
    run_service: HttpRunService | None = None,
) -> FastAPI:
    """Mount control-plane endpoints with operator-provisioned project roles."""
    managed_projects = {
        project
        for member in members
        for project, role in member.project_roles.items()
        if role == "admin"
    }
    if membership is None and (managed_projects or any(not m.project_roles for m in members)):
        raise ValueError("configure PTS_PROJECT_MEMBERSHIP_POSTGRES_DSN for managed membership")
    if durable_approvals and (membership is None or execution_approvals):
        raise ValueError("durable approvals require PostgreSQL and no file approvals")
    principals: dict[str, ProjectMember | ProjectWriter] = {
        writer.token_sha256: writer for writer in writers
    }
    principals.update((member.token_sha256, member.model_copy(deep=True)) for member in members)
    if len(principals) != len(writers) + len(members):
        raise ValueError("duplicate project credential")
    members_by_id = {
        principal.member_id: principal
        for principal in principals.values()
        if isinstance(principal, ProjectMember)
    }
    if len(members_by_id) != len(members):
        raise ValueError("duplicate project member ID")

    def current_members() -> dict[str, ProjectMember]:
        if member_source is None:
            return members_by_id
        try:
            catalog = member_source()
            if membership is None and any(
                not member.project_roles or "admin" in member.project_roles.values()
                for member in catalog
            ):
                raise ValueError
            hashes = [writer.token_sha256 for writer in writers] + [
                member.token_sha256 for member in catalog
            ]
            if len(set(hashes)) != len(hashes):
                raise ValueError
            return {member.member_id: member for member in catalog}
        except (OSError, ValueError, RecursionError):
            raise HTTPException(503, detail={"code": "IDENTITY_CATALOG_UNAVAILABLE"}) from None

    async def authenticate(
        request: Request,
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_BEARER)],
    ) -> ProjectMember | ProjectWriter:
        catalog = await run_in_threadpool(current_members)
        credentials_by_hash = {writer.token_sha256: writer for writer in writers}
        credentials_by_hash.update(
            (member.token_sha256, member) for member in catalog.values() if member.active()
        )
        principal = None
        if (
            credentials is not None
            and len(request.headers.getlist("authorization")) == 1
            and _TOKEN.fullmatch(credentials.credentials)
        ):
            digest = hashlib.sha256(credentials.credentials.encode("ascii")).hexdigest()
            principal = credentials_by_hash.get(digest)
        if principal is None:
            raise HTTPException(
                401,
                detail={"code": "AUTHENTICATION_REQUIRED"},
                headers={"WWW-Authenticate": "Bearer"},
            )
        return principal

    Authenticated = Annotated[ProjectMember | ProjectWriter, Depends(authenticate)]

    async def check_role(
        project_id: str, principal: ProjectMember | ProjectWriter, *allowed_roles: ProjectRole
    ) -> None:
        if isinstance(principal, ProjectWriter):
            role = "editor" if project_id in principal.projects else None
        else:
            role = principal.project_roles.get(project_id)
            if membership is not None and role != "admin":
                role = await run_in_threadpool(
                    membership.role, project_id, principal.member_id, role
                )
        if role not in allowed_roles:
            raise HTTPException(403, detail={"code": "PERMISSION_DENIED"})

    def require_role(*allowed_roles: ProjectRole):
        async def authorize(project_id: str, principal: Authenticated) -> str:
            await check_role(project_id, principal, *allowed_roles)
            return project_id

        return authorize

    authorize_write = require_role("editor", "admin")
    authorize_config = require_role("editor", "operator", "admin")
    authorize_execution = require_role("operator", "admin")
    authorize_read = require_role("viewer", "editor", "operator", "admin")
    approved_targets = {
        (approval.project_id, approval.environment, approval.plan_sha256): approval.target_origins
        for approval in execution_approvals
    }
    if len(approved_targets) != len(execution_approvals):
        raise ValueError("duplicate execution approval")
    fixtures_by_project = {fixture.project_id: fixture for fixture in debug_fixtures}
    if len(fixtures_by_project) != len(debug_fixtures):
        raise ValueError("duplicate HTTP debug fixture project")

    def is_approved(project_id: str, authorization: ExecutionAuthorization) -> bool:
        key = (project_id, authorization.environment, authorization.plan_sha256)
        return approved_targets.get(key) == authorization.target_origins

    app = FastAPI(title="PTS Control Plane")

    if run_service is not None:
        app.state.run_service = run_service
        install_job_schema(app)

        @app.exception_handler(JobError)
        async def job_error(_request: Request, exc: JobError) -> JSONResponse:
            return JSONResponse({"detail": {"code": str(exc)}}, status_code=exc.status)

        @app.put(
            "/api/v1/projects/{project_id}/runs/{run_id}",
            status_code=202,
            openapi_extra={
                "requestBody": {
                    "required": True,
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/HttpRunSubmission"}
                        }
                    },
                }
            },
        )
        async def submit_run(
            project_id: Id,
            run_id: Id,
            request: Request,
            response: Response,
            _authorized: Annotated[str, Depends(authorize_execution)],
            actor: Authenticated,
        ) -> dict:
            submission = await _read_json_request(
                request, HttpRunSubmission, _MAX_ADMISSION_BYTES, "HTTP_RUN"
            )
            response.headers["Cache-Control"] = "no-store"
            return await run_in_threadpool(
                run_service.submit, project_id, run_id, actor.member_id, submission
            )

        @app.get("/api/v1/projects/{project_id}/runs/{run_id}")
        async def read_run(
            project_id: Id,
            run_id: Id,
            response: Response,
            _authorized: Annotated[str, Depends(authorize_read)],
        ) -> dict:
            response.headers["Cache-Control"] = "no-store"
            return await run_in_threadpool(run_service.get, project_id, run_id)

        @app.get("/api/v1/projects/{project_id}/runs/{run_id}/result")
        async def read_run_result(
            project_id: Id,
            run_id: Id,
            response: Response,
            _authorized: Annotated[str, Depends(authorize_read)],
        ) -> dict:
            response.headers["Cache-Control"] = "no-store"
            return await run_in_threadpool(run_service.get_result, project_id, run_id)

    @app.get("/api/v1/session")
    async def session(principal: Authenticated, response: Response) -> dict:
        response.headers["Cache-Control"] = "no-store"
        if isinstance(principal, ProjectWriter):
            return {"kind": "service", "projects": sorted(principal.projects)}
        return {"kind": "member", "member_id": principal.member_id}

    @app.get("/api/v1/projects")
    async def projects(principal: Authenticated, response: Response) -> dict:
        response.headers["Cache-Control"] = "no-store"
        if isinstance(principal, ProjectWriter):
            roles = dict.fromkeys(principal.projects, "editor")
        else:
            roles = principal.project_roles
            if membership is not None:
                roles = await run_in_threadpool(membership.projects, principal.member_id, roles)
        return {
            "items": [
                {"project_id": project, "role": role} for project, role in sorted(roles.items())
            ]
        }

    if fixtures_by_project:
        app.include_router(http_debug_browser)

    @app.exception_handler(HttpDraftVersionError)
    @app.exception_handler(HttpScenarioDraftVersionError)
    async def http_version_error(
        _request: Request, exc: HttpDraftVersionError | HttpScenarioDraftVersionError
    ) -> JSONResponse:
        code = str(exc)
        return JSONResponse({"detail": {"code": code}}, status_code=_HTTP_VERSION_ERRORS[code])

    if membership is not None:

        async def require_admin(project_id: str, principal: Authenticated) -> ProjectMember:
            if (
                not isinstance(principal, ProjectMember)
                or principal.project_roles.get(project_id) != "admin"
            ):
                raise HTTPException(403, detail={"code": "PERMISSION_DENIED"})
            return principal

        @app.exception_handler(ProjectMembershipUnavailable)
        async def membership_unavailable(
            _request: Request, _exc: ProjectMembershipUnavailable
        ) -> JSONResponse:
            return JSONResponse(
                {"detail": {"code": "PROJECT_MEMBERSHIP_UNAVAILABLE"}}, status_code=503
            )

        def current_file_role(project_id: str, member_id: str) -> ManagedRole | None:
            member = current_members().get(member_id)
            if member is None:
                raise HTTPException(404, detail={"code": "PROJECT_MEMBER_NOT_FOUND"})
            role = member.project_roles.get(project_id)
            if role == "admin":
                raise HTTPException(409, detail={"code": "PROJECT_ADMIN_MANAGED_BY_OPERATOR"})
            return role

        Admin = Annotated[ProjectMember, Depends(require_admin)]
        members_path = "/api/v1/projects/{project_id}/members"

        @app.get("/api/v1/projects/{project_id}/environments")
        async def environments(project_id: ID, _admin: Admin) -> dict:
            return {
                "items": ["DEV", "SIT", "UAT", "PRE"],
                "approval_source": ("postgres" if durable_approvals else "legacy-file"),
            }

        @app.get("/api/v1/projects/{project_id}/environments/{environment}/execution-approvals")
        async def execution_approvals_list(
            project_id: ID,
            environment: ExecutionEnvironment,
            _admin: Admin,
            response: Response,
            after: Annotated[Digest | None, Query()] = None,
        ) -> dict:
            response.headers["Cache-Control"] = "no-store"
            return await run_in_threadpool(
                membership.approvals, project_id, environment, after or ""
            )

        @app.get(members_path)
        async def list_members(
            project_id: str, _admin: Admin, after: Annotated[ID | None, Query()] = None
        ) -> MemberPage:
            catalog = {
                member_id: member.project_roles.get(project_id)
                for member_id, member in (await run_in_threadpool(current_members)).items()
                if member.active()
            }
            return await run_in_threadpool(membership.members, project_id, catalog, after or "")

        @app.put(
            f"{members_path}/{{member_id}}",
            openapi_extra={
                "requestBody": {
                    "required": True,
                    "content": {
                        "application/json": {"schema": MemberRoleChange.model_json_schema()}
                    },
                }
            },
        )
        async def set_member(
            project_id: str, member_id: ID, admin: Admin, request: Request
        ) -> MemberGrant:
            fallback = current_file_role(project_id, member_id)
            change = await _read_role_change(request)
            await run_in_threadpool(
                membership.change, project_id, admin.member_id, member_id, fallback, change.role
            )
            return MemberGrant(member_id=member_id, role=change.role)

        @app.delete(f"{members_path}/{{member_id}}", status_code=204)
        async def revoke_member(project_id: str, member_id: ID, admin: Admin) -> Response:
            fallback = current_file_role(project_id, member_id)
            await run_in_threadpool(
                membership.change, project_id, admin.member_id, member_id, fallback, None
            )
            return Response(status_code=204)

        @app.get("/api/v1/projects/{project_id}/audit-logs")
        async def list_audit(
            project_id: str, _admin: Admin, after: Annotated[int, Query(ge=0, le=2**63 - 1)] = 0
        ) -> MembershipAuditPage:
            return await run_in_threadpool(membership.audit, project_id, after)

        async def require_operator(project_id: str, principal: Authenticated) -> ProjectMember:
            if not isinstance(principal, ProjectMember):
                raise HTTPException(403, detail={"code": "PERMISSION_DENIED"})
            await check_role(project_id, principal, "operator", "admin")
            return principal

        @app.post("/api/v1/projects/{project_id}/dataset-execution-admission", status_code=204)
        async def dataset_execution_admission(
            project_id: ID,
            request: Request,
            actor: Annotated[ProjectMember, Depends(require_operator)],
        ) -> Response:
            submission = await _read_json_request(
                request,
                DatasetExecutionAdmissionRequest,
                _MAX_ADMISSION_BYTES,
                "DATASET_EXECUTION_ADMISSION",
            )
            plan = submission.plan
            if isinstance(plan, PublishedDatasetExecutionSelection):
                reference = plan.publication
                if (
                    project_id != reference.project_id
                    or project_id != plan.dataset.dataset_ref.project_id
                ):
                    raise HTTPException(403, detail={"code": "PERMISSION_DENIED"})
                if (
                    "\x00" in project_id
                    or "\x00" in reference.request_id
                    or not HTTP_ASSET_VERSION.fullmatch(str(reference.version))
                ):
                    raise HTTPException(422, detail={"code": "DATASET_EXECUTION_ADMISSION_INVALID"})
                if draft_versions is None:
                    raise HttpDraftVersionError("HTTP_REQUEST_DRAFT_STORAGE_UNAVAILABLE")
                snapshot = await run_in_threadpool(
                    draft_versions.snapshot_published,
                    project_id,
                    reference.request_id,
                    reference.version,
                    reference.content_sha256,
                )
                plan = PublishedDatasetExecutionPlan(
                    schema_version=plan.schema_version, dataset=plan.dataset, snapshot=snapshot
                )
            try:
                authorization = plan.authorization(project_id, submission.environment)
            except LeaseError as exc:
                raise HTTPException(403, detail={"code": exc.code}) from None
            except ValueError:
                raise HTTPException(
                    422, detail={"code": "DATASET_EXECUTION_ADMISSION_INVALID"}
                ) from None
            decision = await run_in_threadpool(
                membership.record_execution_decision,
                project_id,
                actor.member_id,
                actor.project_roles.get(project_id),
                authorization,
                configured_approval=(
                    None if durable_approvals else is_approved(project_id, authorization)
                ),
            )
            if decision != "authorized":
                raise HTTPException(403, detail={"code": decision.upper()})
            return Response(status_code=204)

        if scenario_versions is not None:

            @app.post(
                "/api/v1/projects/{project_id}/http-scenario-drafts/{scenario_id}"
                "/versions/{version}/execution-admission",
                status_code=204,
                openapi_extra={
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": SerialScenarioAdmissionRequest.model_json_schema()
                            }
                        },
                    }
                },
            )
            async def serial_scenario_execution_admission(
                project_id: ID,
                scenario_id: str,
                version: str,
                request: Request,
                actor: Annotated[ProjectMember, Depends(require_operator)],
            ) -> Response:
                error = "HTTP_SCENARIO_EXECUTION_ADMISSION"
                try:
                    key = _http_version_key(project_id, scenario_id, version)
                except ValueError:
                    raise HTTPException(422, detail={"code": f"{error}_INVALID"}) from None
                submission = await _read_json_request(
                    request, SerialScenarioAdmissionRequest, _MAX_SCENARIO_ADMISSION_BYTES, error
                )
                snapshot = await run_in_threadpool(
                    scenario_versions.snapshot, *key, submission.content_sha256
                )
                if snapshot.digest != submission.snapshot_digest:
                    raise HttpScenarioDraftVersionError("HTTP_SCENARIO_DRAFT_REF_MISMATCH")
                try:
                    authorization = serial_execution_authorization(snapshot, submission.environment)
                except HttpScenarioDraftVersionError:
                    raise
                except ValueError:
                    raise HTTPException(422, detail={"code": f"{error}_INVALID"}) from None
                decision = await run_in_threadpool(
                    membership.record_execution_decision,
                    project_id,
                    actor.member_id,
                    actor.project_roles.get(project_id),
                    authorization,
                )
                if decision != "authorized":
                    raise HTTPException(403, detail={"code": decision.upper()})
                return Response(status_code=204)

        @app.get("/api/v1/projects/{project_id}/execution-audit-logs")
        async def list_execution_audit(
            project_id: str, _admin: Admin, after: Annotated[int, Query(ge=0, le=2**63 - 1)] = 0
        ) -> ExecutionAuditPage:
            return await run_in_threadpool(membership.execution_audit, project_id, after)

    app.include_router(
        dataset_upload_router(store, authorize_write, limits=limits), prefix="/api/v1"
    )

    draft_body = {
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": HttpDraftImport.model_json_schema()}},
        }
    }

    @app.post("/api/v1/projects/{project_id}/http-request-drafts", openapi_extra=draft_body)
    async def import_http_draft(
        request: Request,
        response: Response,
        authorized_project: Annotated[str, Depends(authorize_write)],
    ) -> HttpRequestDraft:
        submission = await _read_json_request(
            request, HttpDraftImport, _MAX_DRAFT_BYTES, "HTTP_REQUEST_DRAFT"
        )
        draft = _parse_http_draft(authorized_project, submission)
        response.headers["Cache-Control"] = "no-store"
        return draft

    draft_edit_body = {
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {"schema": {"$ref": "#/components/schemas/HttpRequestDraft"}}
            },
        }
    }

    @app.post(
        "/api/v1/projects/{project_id}/http-request-drafts/edit", openapi_extra=draft_edit_body
    )
    async def edit_http_draft(
        request: Request,
        response: Response,
        authorized_project: Annotated[str, Depends(authorize_write)],
    ) -> HttpRequestDraft:
        draft = await _read_json_request(
            request, HttpRequestDraft, _MAX_DRAFT_BYTES, "HTTP_REQUEST_DRAFT"
        )
        try:
            validate_http_request_draft_edit(authorized_project, draft)
        except DraftError as exc:
            raise HTTPException(422, detail={"code": str(exc)}) from None
        response.headers["Cache-Control"] = "no-store"
        return draft

    if draft_versions is not None:
        draft_version_path = "/api/v1/projects/{project_id}/apis/{request_id}/versions/{version}"
        publication_path = f"{draft_version_path}/publication"

        async def draft_version_key(
            request_id: str,
            version: str,
            authorized_project: Annotated[str, Depends(authorize_write)],
        ) -> tuple[str, str, int]:
            try:
                return _http_version_key(authorized_project, request_id, version)
            except ValueError:
                raise HttpDraftVersionError("HTTP_REQUEST_DRAFT_INVALID") from None

        DraftVersionKey = Annotated[tuple[str, str, int], Depends(draft_version_key)]

        @app.put(draft_version_path, openapi_extra=draft_edit_body)
        async def save_http_draft(
            request: Request, response: Response, key: DraftVersionKey
        ) -> HttpDraftVersion:
            draft = await _read_json_request(
                request, HttpRequestDraft, _MAX_DRAFT_BYTES, "HTTP_REQUEST_DRAFT"
            )
            saved = await run_in_threadpool(draft_versions.save, *key, draft)
            response.headers["Cache-Control"] = "no-store"
            return saved

        @app.get(draft_version_path)
        async def read_http_draft(response: Response, key: DraftVersionKey) -> HttpDraftVersion:
            saved = await run_in_threadpool(draft_versions.read, *key)
            response.headers["Cache-Control"] = "no-store"
            return saved

        @app.put(
            publication_path,
            openapi_extra={
                "requestBody": {
                    "required": True,
                    "content": {
                        "application/json": {"schema": HttpDraftPublication.model_json_schema()}
                    },
                }
            },
        )
        async def publish_http_draft(
            request: Request, response: Response, key: DraftVersionKey
        ) -> HttpPublishedVersion:
            submission = await _read_json_request(
                request,
                HttpDraftPublication,
                _MAX_PUBLICATION_BYTES,
                "HTTP_REQUEST_DRAFT_PUBLICATION",
            )
            reference = await run_in_threadpool(
                draft_versions.publish, *key, submission.content_sha256
            )
            response.headers["Cache-Control"] = "no-store"
            return reference

        content_checksum_query = {
            "parameters": [
                {
                    "name": "content_sha256",
                    "in": "query",
                    "required": True,
                    "schema": HttpDraftPublication.model_json_schema()["properties"][
                        "content_sha256"
                    ],
                }
            ]
        }

        def publication_checksum(request: Request) -> str:
            try:
                return _http_content_checksum(request)
            except ValueError:
                raise HttpDraftVersionError("HTTP_REQUEST_DRAFT_PUBLICATION_INVALID") from None

        PublicationChecksum = Annotated[str, Depends(publication_checksum)]

        @app.get(publication_path, openapi_extra=content_checksum_query)
        async def resolve_http_publication(
            response: Response, key: DraftVersionKey, checksum: PublicationChecksum
        ) -> HttpPublishedVersion:
            resolved = await run_in_threadpool(draft_versions.resolve_published, *key, checksum)
            response.headers["Cache-Control"] = "no-store"
            return resolved

        @app.get(f"{publication_path}/snapshot", openapi_extra=content_checksum_query)
        async def snapshot_http_publication(
            response: Response, key: DraftVersionKey, checksum: PublicationChecksum
        ) -> PublishedSnapshot:
            snapshot = await run_in_threadpool(draft_versions.snapshot_published, *key, checksum)
            response.headers["Cache-Control"] = "no-store"
            return snapshot

        scenario_draft_path = "/api/v1/projects/{project_id}/http-scenario-drafts"
        scenario_body = {
            "requestBody": {
                "required": True,
                "content": {
                    "application/json": {
                        "schema": {"$ref": "#/components/schemas/SerialHttpScenarioDraft"}
                    }
                },
            }
        }

        @app.post(f"{scenario_draft_path}/validate", openapi_extra=scenario_body)
        async def validate_serial_http_scenario_draft(
            request: Request,
            response: Response,
            authorized_project: Annotated[str, Depends(authorize_write)],
        ) -> SerialHttpScenarioDraft:
            draft = await _read_json_request(
                request, SerialHttpScenarioDraft, _MAX_SCENARIO_DRAFT_BYTES, "HTTP_SCENARIO_DRAFT"
            )
            result = await run_in_threadpool(
                validate_serial_http_scenario, draft_versions, authorized_project, draft
            )
            response.headers["Cache-Control"] = "no-store"
            return result

        if scenario_versions is not None:
            app.include_router(http_scenario_browser)
            scenario_version_path = f"{scenario_draft_path}/{{scenario_id}}/versions/{{version}}"

            async def scenario_version_key(
                scenario_id: str,
                version: str,
                authorized_project: Annotated[str, Depends(authorize_write)],
            ) -> tuple[str, str, int]:
                try:
                    return _http_version_key(authorized_project, scenario_id, version)
                except ValueError:
                    raise HttpScenarioDraftVersionError("HTTP_SCENARIO_DRAFT_INVALID") from None

            ScenarioVersionKey = Annotated[tuple[str, str, int], Depends(scenario_version_key)]

            @app.put(scenario_version_path, openapi_extra=scenario_body)
            async def save_http_scenario_draft(
                request: Request, response: Response, key: ScenarioVersionKey
            ) -> HttpScenarioDraftVersion:
                draft = await _read_json_request(
                    request,
                    SerialHttpScenarioDraft,
                    _MAX_SCENARIO_DRAFT_BYTES,
                    "HTTP_SCENARIO_DRAFT",
                )
                saved = await run_in_threadpool(scenario_versions.save, *key, draft)
                response.headers["Cache-Control"] = "no-store"
                return saved

            @app.get(scenario_version_path)
            async def read_http_scenario_draft(
                response: Response, key: ScenarioVersionKey
            ) -> HttpScenarioDraftVersion:
                saved = await run_in_threadpool(scenario_versions.read, *key)
                response.headers["Cache-Control"] = "no-store"
                return saved

            @app.get(f"{scenario_version_path}/snapshot", openapi_extra=content_checksum_query)
            async def snapshot_http_scenario_draft(
                request: Request, response: Response, key: ScenarioVersionKey
            ) -> SerialHttpScenarioSnapshot:
                try:
                    checksum = _http_content_checksum(request)
                except ValueError:
                    raise HttpScenarioDraftVersionError("HTTP_SCENARIO_DRAFT_INVALID") from None
                snapshot = await run_in_threadpool(scenario_versions.snapshot, *key, checksum)
                response.headers["Cache-Control"] = "no-store"
                return snapshot

    @app.post(
        "/api/v1/projects/{project_id}/http-request-debug",
        response_model_exclude_none=True,
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {
                    "application/json": {"schema": HttpDebugSubmission.model_json_schema()}
                },
            }
        },
    )
    async def debug_http_draft(
        request: Request,
        response: Response,
        authorized_project: Annotated[str, Depends(authorize_write)],
    ) -> HttpDebugResult:
        fixture = fixtures_by_project.get(authorized_project)
        if fixture is None:
            raise HTTPException(403, detail={"code": "HTTP_DEBUG_TARGET_DENIED"})
        submission = await _read_json_request(
            request, HttpDebugSubmission, _MAX_DRAFT_BYTES, "HTTP_REQUEST_DRAFT"
        )
        draft = _parse_http_draft(authorized_project, submission)
        try:
            result = await debug_http_request(
                draft, fixture, expected_status=submission.expected_status
            )
        except HttpDebugError as exc:
            raise HTTPException(exc.status, detail={"code": str(exc)}) from None
        response.headers["Cache-Control"] = "no-store"
        return result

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

    @app.post(
        "/api/v1/projects/{project_id}/execution-authorization",
        status_code=204,
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {
                    "application/json": {"schema": ExecutionAuthorization.model_json_schema()}
                },
            }
        },
    )
    async def execution_authorization(
        request: Request,
        authorized_project: Annotated[str, Depends(authorize_execution)],
        actor: Authenticated,
    ) -> Response:
        submission = await _read_json_request(
            request, ExecutionAuthorization, _MAX_EXECUTION_BYTES, "EXECUTION_AUTHORIZATION"
        )
        if durable_approvals:
            decision = await run_in_threadpool(
                membership.record_execution_decision,
                authorized_project,
                actor.member_id,
                actor.project_roles.get(authorized_project),
                submission,
            )
            if decision != "authorized":
                raise HTTPException(403, detail={"code": decision.upper()})
        elif not is_approved(authorized_project, submission):
            raise HTTPException(403, detail={"code": "EXECUTION_NOT_APPROVED"})
        return Response(status_code=204)

    return app


def _http_content_checksum(request: Request) -> str:
    (checksum,) = request.query_params.getlist("content_sha256")
    return HttpDraftPublication(content_sha256=checksum).content_sha256


def _http_version_key(project_id: str, asset_id: str, version: str) -> tuple[str, str, int]:
    _DRAFT_ASSET_ID.validate_python(asset_id)
    _DRAFT_ASSET_ID.validate_python(project_id)
    if "\x00" in asset_id or "\x00" in project_id or not HTTP_ASSET_VERSION.fullmatch(version):
        raise ValueError
    return project_id, asset_id, int(version)


def _parse_http_draft(project_id: str, submission: HttpDraftImport) -> HttpRequestDraft:
    try:
        return parse_http_request_draft(project_id, submission.request_id, submission.source)
    except DraftError as exc:
        raise HTTPException(422, detail={"code": str(exc)}) from None


async def _read_json_request[Submission: Contract](
    request: Request, model: type[Submission], limit: int, error_prefix: str
) -> Submission:
    content_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    encoding = request.headers.get("content-encoding", "identity").strip().lower()
    if content_type != "application/json" or encoding != "identity":
        raise HTTPException(415, detail={"code": f"{error_prefix}_FORMAT_UNSUPPORTED"})
    body = bytearray()
    try:
        async for chunk in request.stream():
            if len(body) + len(chunk) > limit:
                raise HTTPException(413, detail={"code": f"{error_prefix}_LIMIT_EXCEEDED"})
            body.extend(chunk)
        return model.model_validate(strict_json(body.decode("utf-8")))
    except ClientDisconnect:
        raise HTTPException(400, detail={"code": f"{error_prefix}_INTERRUPTED"}) from None
    except (ValueError, RecursionError):
        raise HTTPException(422, detail={"code": f"{error_prefix}_INVALID"}) from None


async def _read_role_change(request: Request) -> MemberRoleChange:
    content_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    encoding = request.headers.get("content-encoding", "identity").strip().lower()
    if content_type != "application/json" or encoding != "identity":
        raise HTTPException(415, detail={"code": "PROJECT_MEMBER_FORMAT_UNSUPPORTED"})
    body = bytearray()
    try:
        async for chunk in request.stream():
            if len(body) + len(chunk) > _MAX_ROLE_BYTES:
                raise HTTPException(413, detail={"code": "PROJECT_MEMBER_LIMIT_EXCEEDED"})
            body.extend(chunk)
        return MemberRoleChange.model_validate(strict_json(body.decode("utf-8")))
    except ClientDisconnect:
        raise HTTPException(400, detail={"code": "PROJECT_MEMBER_REQUEST_INTERRUPTED"}) from None
    except (ValueError, RecursionError):
        raise HTTPException(422, detail={"code": "PROJECT_MEMBER_ROLE_INVALID"}) from None


def app_from_environment(environ: dict[str, str] | None = None) -> FastAPI:
    """ASGI factory using operator-owned grants and a configured dataset store."""
    source = os.environ if environ is None else environ
    writers_file = source.get("PTS_PROJECT_WRITERS_FILE")
    members_file = source.get("PTS_PROJECT_MEMBERS_FILE")
    if not (writers_file or members_file):
        raise ValueError("configure PTS_PROJECT_WRITERS_FILE or PTS_PROJECT_MEMBERS_FILE")
    writers = ()
    if writers_file:
        raw_writers = Path(writers_file).read_text(encoding="utf-8")
        # Check duplicate keys/non-finite values before typed JSON parsing.
        strict_json(raw_writers)
        writers = TypeAdapter(tuple[ProjectWriter, ...]).validate_json(raw_writers)
    members = ()
    if members_file:
        members = read_project_members(members_file)
    sqlite_path = source.get("PTS_DATASET_DB", "")
    postgres_dsn = source.get("PTS_DATASET_POSTGRES_DSN", "")
    if bool(sqlite_path) == bool(postgres_dsn):
        raise ValueError("configure exactly one of PTS_DATASET_DB or PTS_DATASET_POSTGRES_DSN")
    store: DatasetStore
    if postgres_dsn:
        store = PostgresDatasetVersionStore(postgres_dsn)
        draft_rows = PostgresVersionRows(postgres_dsn, VersionTable.HTTP_DRAFT)
        publication_rows = PostgresVersionRows(postgres_dsn, VersionTable.HTTP_PUBLICATION)
        scenario_rows = PostgresVersionRows(postgres_dsn, VersionTable.HTTP_SCENARIO_DRAFT)
    else:
        path = Path(sqlite_path)
        store = DatasetVersionStore(path)
        draft_rows = SQLiteVersionRows(path, VersionTable.HTTP_DRAFT)
        publication_rows = SQLiteVersionRows(path, VersionTable.HTTP_PUBLICATION)
        scenario_rows = SQLiteVersionRows(path, VersionTable.HTTP_SCENARIO_DRAFT)
    membership_dsn = source.get("PTS_PROJECT_MEMBERSHIP_POSTGRES_DSN")
    membership = PostgresProjectMembership(membership_dsn) if membership_dsn else None
    approvals_file = source.get("PTS_EXECUTION_APPROVALS_FILE")
    if approvals_file and source.get("PTS_DURABLE_EXECUTION_APPROVALS") == "1":
        raise ValueError("formal runtime uses durable approvals only")
    approvals = ()
    if approvals_file:
        approvals = TypeAdapter(tuple[ExecutionApproval, ...]).validate_python(
            strict_json(Path(approvals_file).read_text(encoding="utf-8"))
        )
    debug_fixtures_file = source.get("PTS_HTTP_DEBUG_FIXTURES_FILE")
    debug_fixtures = ()
    if debug_fixtures_file:
        try:
            debug_fixtures = TypeAdapter(tuple[HttpDebugFixture, ...]).validate_python(
                strict_json(Path(debug_fixtures_file).read_text(encoding="utf-8"))
            )
        except (OSError, ValueError, RecursionError):
            raise ValueError("invalid PTS_HTTP_DEBUG_FIXTURES_FILE") from None
    draft_versions = HttpDraftVersionStore(draft_rows, publication_rows)
    run_service = None
    if source.get("PTS_RUN_PLACEMENTS_FILE"):
        if (
            not postgres_dsn
            or not members_file
            or source.get("PTS_DURABLE_EXECUTION_APPROVALS") != "1"
        ):
            raise ValueError(
                "formal jobs require PostgreSQL, member identities and durable approvals"
            )
        run_service = HttpRunService.from_file(
            postgres_dsn, members_file, source["PTS_RUN_PLACEMENTS_FILE"], draft_versions
        )
    return create_control_plane(
        store,
        writers,
        members=members,
        member_source=(lambda: read_project_members(members_file)) if members_file else None,
        durable_approvals=source.get("PTS_DURABLE_EXECUTION_APPROVALS") == "1",
        run_service=run_service,
        membership=membership,
        execution_approvals=approvals,
        debug_fixtures=debug_fixtures,
        draft_versions=draft_versions,
        scenario_versions=HttpScenarioDraftVersionStore(scenario_rows, draft_versions),
    )
