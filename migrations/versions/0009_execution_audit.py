"""Persist formal dataset plan authorization decisions."""

from alembic import op

revision = "0009_execution_audit"
down_revision = "0008_project_membership"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE project_execution_audit (
            event_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            project_id TEXT NOT NULL,
            actor_member_id TEXT NOT NULL,
            environment TEXT NOT NULL CHECK (environment IN ('DEV', 'SIT', 'UAT', 'PRE')),
            plan_sha256 TEXT NOT NULL CHECK (plan_sha256 ~ '^[0-9a-f]{64}$'),
            decision TEXT NOT NULL CHECK (
                decision IN ('authorized', 'permission_denied', 'execution_not_approved')
            ),
            occurred_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
        )
    """)
    op.execute("""
        CREATE INDEX project_execution_audit_project_events
        ON project_execution_audit (project_id, event_id)
    """)


def downgrade() -> None:
    raise RuntimeError("Project execution audit history must be preserved")
