"""Persist project member role overrides and their audit history."""

from alembic import op

revision = "0008_project_membership"
down_revision = "0007_dataset_exhaustion"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE project_member_roles (
            project_id TEXT NOT NULL,
            member_id TEXT NOT NULL,
            role TEXT CHECK (role IN ('editor', 'operator', 'viewer')),
            PRIMARY KEY (project_id, member_id)
        )
    """)
    op.execute("""
        CREATE TABLE project_membership_audit (
            event_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            project_id TEXT NOT NULL,
            actor_member_id TEXT NOT NULL,
            target_member_id TEXT NOT NULL,
            before_role TEXT CHECK (before_role IN ('editor', 'operator', 'viewer')),
            after_role TEXT CHECK (after_role IN ('editor', 'operator', 'viewer')),
            occurred_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            CHECK (before_role IS DISTINCT FROM after_role)
        )
    """)
    op.execute("""
        CREATE INDEX project_membership_audit_project_events
        ON project_membership_audit (project_id, event_id)
    """)


def downgrade() -> None:
    raise RuntimeError("Project member grants and their audit history must be preserved")
