"""Durable role overrides and project-scoped authorization audit history."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Literal

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from pts_platform.datasets.models import ID, Contract, Digest
from pts_platform.execution_authorization import ExecutionAuthorization, ExecutionEnvironment

ManagedRole = Literal["editor", "operator", "viewer"]
ProjectRole = Literal["editor", "operator", "viewer", "admin"]
ExecutionDecision = Literal["authorized", "permission_denied", "execution_not_approved"]
PAGE_SIZE = 100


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
        row = db.execute(
            "SELECT role FROM project_member_roles WHERE project_id = %s AND member_id = %s",
            (project_id, member_id),
        ).fetchone()
        return fallback if row is None else row[0]

    def role(
        self, project_id: str, member_id: str, fallback: ManagedRole | None
    ) -> ManagedRole | None:
        with self._connection() as db:
            return self._role(db, project_id, member_id, fallback)

    @staticmethod
    def _lock_project(db: psycopg.Connection, project_id: str) -> None:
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
            self._lock_project(db, project_id)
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
        approved: bool,
    ) -> ExecutionDecision:
        with self._connection() as db:
            self._lock_project(db, project_id)
            role = file_role
            if role != "admin":
                role = self._role(db, project_id, member_id, role)
            decision: ExecutionDecision
            if role not in ("admin", "operator"):
                decision = "permission_denied"
            elif not approved:
                decision = "execution_not_approved"
            else:
                decision = "authorized"
            db.execute(
                """
                INSERT INTO project_execution_audit
                    (project_id, actor_member_id, environment, plan_sha256, decision)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (
                    project_id,
                    member_id,
                    authorization.environment,
                    authorization.plan_sha256,
                    decision,
                ),
            )
        return decision

    def execution_audit(self, project_id: str, after: int) -> ExecutionAuditPage:
        with self._connection() as db:
            rows = (
                db.cursor(row_factory=dict_row)
                .execute(
                    """
                SELECT event_id, project_id, actor_member_id, environment,
                       plan_sha256, decision, occurred_at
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
