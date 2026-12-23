"""Durable role overrides and project-scoped authorization audit history."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import psycopg
from psycopg import IsolationLevel
from psycopg.rows import dict_row, tuple_row
from psycopg.types.json import Jsonb
from pydantic import AwareDatetime, Field, StrictBool, TypeAdapter

from pts_platform.datasets.models import ID, Contract, Digest
from pts_platform.execution_authorization import (
    ExecutionApproval,
    ExecutionAuthorization,
    ExecutionEnvironment,
)
from pts_platform.http_spec.models import strict_json

ManagedRole = Literal["editor", "operator", "viewer"]
ProjectRole = Literal["editor", "operator", "viewer", "admin"]
ExecutionDecision = Literal[
    "authorized", "permission_denied", "execution_not_approved", "execution_plan_invalid"
]
ExecutionPhase = Literal["admission", "reservation", "staging", "connection"]
PAGE_SIZE = 100


class ProjectMember(Contract):
    member_id: ID
    token_sha256: Digest = Field(repr=False)
    project_roles: dict[ID, ProjectRole]
    enabled: StrictBool = True
    expires_at: AwareDatetime | None = None

    def active(self) -> bool:
        return self.enabled and (self.expires_at is None or self.expires_at > datetime.now(UTC))


def read_project_members(path: str) -> tuple[ProjectMember, ...]:
    members = TypeAdapter(tuple[ProjectMember, ...]).validate_python(
        strict_json(Path(path).read_text(encoding="utf-8"))
    )
    if len({member.member_id for member in members}) != len(members):
        raise ValueError("duplicate project member ID")
    if len({member.token_sha256 for member in members}) != len(members):
        raise ValueError("duplicate project credential")
    return members


class MemberCatalogUnavailable(Exception):
    pass


def execution_member_roles(path: str) -> dict[str, dict[str, ProjectRole]]:
    try:
        members = read_project_members(path)
    except (OSError, ValueError, RecursionError):
        raise MemberCatalogUnavailable from None
    return {member.member_id: member.project_roles for member in members if member.active()}


class MemberRoleChange(Contract):
    role: ManagedRole


class MemberGrant(Contract):
    member_id: ID
    role: ProjectRole


class MembershipEvent(Contract):
    event_id: int
    project_id: ID
    actor_member_id: ID
    target_member_id: ID
    before_role: ManagedRole | None
    after_role: ManagedRole | None
    occurred_at: datetime


class MemberPage(Contract):
    items: tuple[MemberGrant, ...]
    next_after: str | None


class MembershipAuditPage(Contract):
    items: tuple[MembershipEvent, ...]
    next_after: int | None


class ExecutionEvent(Contract):
    event_id: int
    project_id: ID
    actor_member_id: ID
    environment: ExecutionEnvironment
    plan_sha256: Digest
    decision: ExecutionDecision
    phase: ExecutionPhase
    fencing_token: int | None
    occurred_at: datetime


class ExecutionAuditPage(Contract):
    items: tuple[ExecutionEvent, ...]
    next_after: int | None


class ProjectMembershipUnavailable(Exception):
    """A project membership operation could not be confirmed."""


class PostgresProjectMembership:
    def __init__(self, dsn: str):
        self._dsn = dsn

    @contextmanager
    def _connection(self) -> Iterator[psycopg.Connection]:
        try:
            with psycopg.connect(self._dsn) as db:
                db.isolation_level = IsolationLevel.READ_COMMITTED
                yield db
        except psycopg.Error:
            raise ProjectMembershipUnavailable from None

    @staticmethod
    def _role(
        db: psycopg.Connection,
        project_id: str,
        member_id: str,
        fallback: ManagedRole | None,
    ) -> ManagedRole | None:
        with db.cursor(row_factory=tuple_row) as cursor:
            row = cursor.execute(
                "SELECT role FROM project_member_roles WHERE project_id = %s AND member_id = %s",
                (project_id, member_id),
            ).fetchone()
        return fallback if row is None else row[0]

    def role(
        self, project_id: str, member_id: str, fallback: ManagedRole | None
    ) -> ManagedRole | None:
        with self._connection() as db:
            return self._role(db, project_id, member_id, fallback)

    def projects(self, member_id: str, fallback: dict[str, ProjectRole]) -> dict[str, ProjectRole]:
        with self._connection() as db:
            overrides = db.execute(
                "SELECT project_id, role FROM project_member_roles WHERE member_id = %s",
                (member_id,),
            ).fetchall()
        result = dict(fallback)
        for project, role in overrides:
            if result.get(project) == "admin":
                continue
            if role is None:
                result.pop(project, None)
            else:
                result[project] = role
        return result

    @staticmethod
    def lock_project(db: psycopg.Connection, project_id: str) -> None:
        # Serialize role changes and audit writes through commit, including across replicas.
        db.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
            (f"pts:project-membership:{project_id}",),
        )

    def change(
        self,
        project_id: str,
        actor_member_id: str,
        member_id: str,
        fallback: ManagedRole | None,
        role: ManagedRole | None,
    ) -> None:
        with self._connection() as db:
            self.lock_project(db, project_id)
            before = self._role(db, project_id, member_id, fallback)
            if before == role:
                return
            db.execute(
                """
                INSERT INTO project_member_roles (project_id, member_id, role)
                VALUES (%s, %s, %s)
                ON CONFLICT (project_id, member_id) DO UPDATE SET role = EXCLUDED.role
                """,
                (project_id, member_id, role),
            )
            db.execute(
                """
                INSERT INTO project_membership_audit
                    (project_id, actor_member_id, target_member_id, before_role, after_role)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (project_id, actor_member_id, member_id, before, role),
            )

    def record_execution_decision(
        self,
        project_id: str,
        member_id: str,
        file_role: ProjectRole | None,
        authorization: ExecutionAuthorization,
        *,
        configured_approval: bool | None = None,
    ) -> ExecutionDecision:
        with self._connection() as db:
            self.lock_project(db, project_id)
            approved = (
                self.execution_approved(db, project_id, authorization)
                if configured_approval is None
                else configured_approval
            )
            decision = self.execution_decision(db, project_id, member_id, file_role, approved)
            self.audit_execution(
                db,
                project_id,
                member_id,
                authorization.environment,
                authorization.plan_sha256,
                decision,
                "admission",
            )
        return decision

    @classmethod
    def execution_decision(
        cls,
        db: psycopg.Connection,
        project_id: str,
        member_id: str,
        file_role: ProjectRole | None,
        approved: bool,
    ) -> ExecutionDecision:
        role = (
            file_role if file_role == "admin" else cls._role(db, project_id, member_id, file_role)
        )
        if role not in ("admin", "operator"):
            return "permission_denied"
        return "authorized" if approved else "execution_not_approved"

    @staticmethod
    def audit_execution(
        db: psycopg.Connection,
        project_id: str,
        member_id: str,
        environment: ExecutionEnvironment,
        plan_sha256: str,
        decision: ExecutionDecision,
        phase: ExecutionPhase,
        fencing_token: int | None = None,
    ) -> None:
        db.execute(
            """
            INSERT INTO project_execution_audit
                (project_id, actor_member_id, environment, plan_sha256,
                 decision, phase, fencing_token)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            (project_id, member_id, environment, plan_sha256, decision, phase, fencing_token),
        )

    def replace_execution_approvals(
        self, project_id: ID, approvals: tuple[ExecutionApproval, ...]
    ) -> None:
        """Replace one project's formal approvals through the trusted maintenance interface."""
        if any(approval.project_id != project_id for approval in approvals):
            raise ValueError("execution approval belongs to another project")
        if len({(a.environment, a.plan_sha256) for a in approvals}) != len(approvals):
            raise ValueError("duplicate execution approval")
        with self._connection() as db:
            self.lock_project(db, project_id)
            db.execute(
                "DELETE FROM project_execution_approvals WHERE project_id = %s", (project_id,)
            )
            with db.cursor() as cursor:
                cursor.executemany(
                    """
                    INSERT INTO project_execution_approvals
                        (project_id, environment, plan_sha256, target_origins)
                    VALUES (%s, %s, %s, %s)
                    """,
                    [
                        (project_id, a.environment, a.plan_sha256, list(a.target_origins))
                        for a in approvals
                    ],
                )

    def approvals(
        self, project_id: str, environment: ExecutionEnvironment, after: str = ""
    ) -> dict:
        with self._connection() as db:
            rows = db.execute(
                """
                SELECT plan_sha256, target_origins FROM project_execution_approvals
                WHERE project_id = %s AND environment = %s AND plan_sha256 > %s
                ORDER BY plan_sha256 LIMIT %s
                """,
                (project_id, environment, after, PAGE_SIZE + 1),
            ).fetchall()
        return {
            "items": [
                ExecutionApproval(
                    project_id=project_id,
                    environment=environment,
                    plan_sha256=digest,
                    target_origins=origins,
                ).model_dump(mode="json")
                for digest, origins in rows[:PAGE_SIZE]
            ],
            "next_after": rows[PAGE_SIZE - 1][0] if len(rows) > PAGE_SIZE else None,
        }

    @staticmethod
    def execution_approved(
        db: psycopg.Connection, project_id: str, authorization: ExecutionAuthorization
    ) -> bool:
        with db.cursor(row_factory=tuple_row) as cursor:
            row = cursor.execute(
                """
                SELECT target_origins FROM project_execution_approvals
                WHERE project_id = %s AND environment = %s AND plan_sha256 = %s
                """,
                (project_id, authorization.environment, authorization.plan_sha256),
            ).fetchone()
        return row is not None and tuple(row[0]) == authorization.target_origins

    def execution_audit(self, project_id: str, after: int) -> ExecutionAuditPage:
        with self._connection() as db:
            rows = (
                db.cursor(row_factory=dict_row)
                .execute(
                    """
                SELECT event_id, project_id, actor_member_id, environment,
                       plan_sha256, decision, phase, fencing_token, occurred_at
                FROM project_execution_audit
                WHERE project_id = %s AND event_id > %s
                ORDER BY event_id
                LIMIT %s
                """,
                    (project_id, after, PAGE_SIZE + 1),
                )
                .fetchall()
            )
        items = tuple(ExecutionEvent.model_validate(row) for row in rows[:PAGE_SIZE])
        return ExecutionAuditPage(
            items=items, next_after=items[-1].event_id if len(rows) > PAGE_SIZE else None
        )

    def members(
        self, project_id: str, catalog: dict[str, ProjectRole | None], after: str
    ) -> MemberPage:
        with self._connection() as db:
            rows = db.execute(
                """
                SELECT member_id, effective_role
                FROM (
                    SELECT catalog.key AS member_id,
                           CASE WHEN catalog.value = 'admin' OR overrides.member_id IS NULL
                                THEN catalog.value ELSE overrides.role END AS effective_role
                    FROM jsonb_each_text(%s) AS catalog
                    LEFT JOIN project_member_roles AS overrides
                        ON overrides.project_id = %s AND overrides.member_id = catalog.key
                ) AS grants
                WHERE member_id COLLATE "C" > %s AND effective_role IS NOT NULL
                ORDER BY member_id COLLATE "C"
                LIMIT %s
                """,
                (Jsonb(catalog), project_id, after, PAGE_SIZE + 1),
            ).fetchall()
        items = tuple(
            MemberGrant(member_id=member_id, role=role) for member_id, role in rows[:PAGE_SIZE]
        )
        return MemberPage(
            items=items, next_after=items[-1].member_id if len(rows) > PAGE_SIZE else None
        )

    def audit(self, project_id: str, after: int) -> MembershipAuditPage:
        with self._connection() as db:
            rows = (
                db.cursor(row_factory=dict_row)
                .execute(
                    """
                SELECT event_id, project_id, actor_member_id, target_member_id,
                       before_role, after_role, occurred_at
                FROM project_membership_audit
                WHERE project_id = %s AND event_id > %s
                ORDER BY event_id
                LIMIT %s
                """,
                    (project_id, after, PAGE_SIZE + 1),
                )
                .fetchall()
            )
        items = tuple(MembershipEvent.model_validate(row) for row in rows[:PAGE_SIZE])
        return MembershipAuditPage(
            items=items, next_after=items[-1].event_id if len(rows) > PAGE_SIZE else None
        )
