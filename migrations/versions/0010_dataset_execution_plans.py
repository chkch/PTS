"""Bind formal dataset reservations and staged commands to approved plans."""

from alembic import op

revision = "0010_dataset_execution_plans"
down_revision = "0009_execution_audit"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE project_execution_approvals (
            project_id TEXT NOT NULL,
            environment TEXT NOT NULL CHECK (environment IN ('DEV', 'SIT', 'UAT', 'PRE')),
            plan_sha256 TEXT NOT NULL CHECK (plan_sha256 ~ '^[0-9a-f]{64}$'),
            target_origins TEXT[] NOT NULL,
            PRIMARY KEY (project_id, environment, plan_sha256)
        )
    """)
    op.execute("""
        CREATE TABLE dataset_execution_plans (
            fencing_token BIGINT PRIMARY KEY REFERENCES dataset_allocations (fencing_token),
            actor_member_id TEXT NOT NULL,
            environment TEXT NOT NULL CHECK (environment IN ('DEV', 'SIT', 'UAT', 'PRE')),
            plan_sha256 TEXT NOT NULL CHECK (plan_sha256 ~ '^[0-9a-f]{64}$'),
            plan JSONB NOT NULL
        )
    """)
    op.execute("""
        ALTER TABLE outbox_events
            DROP CONSTRAINT outbox_events_event_type_check,
            ADD CHECK (event_type IN ('reserved', 'closed', 'stop_requested', 'formal_reserved'))
    """)
    op.execute("""
        ALTER TABLE runner_commands
            ADD COLUMN formal BOOLEAN NOT NULL DEFAULT false,
            ADD CHECK (NOT formal OR acknowledged_at IS NULL)
    """)
    op.execute("""
        ALTER TABLE project_execution_audit
            DROP CONSTRAINT project_execution_audit_decision_check,
            ADD CHECK (decision IN (
                'authorized', 'permission_denied', 'execution_not_approved',
                'execution_plan_invalid'
            )),
            ADD COLUMN phase TEXT NOT NULL DEFAULT 'admission'
                CHECK (phase IN ('admission', 'reservation', 'staging')),
            ADD COLUMN fencing_token BIGINT REFERENCES dataset_execution_plans (fencing_token)
    """)


def downgrade() -> None:
    raise RuntimeError("Execution plans and audit history must be preserved")
