"""Record connection-time authorization in the project execution audit."""

from alembic import op

revision = "0011_execution_connection_audit"
down_revision = "0010_dataset_execution_plans"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE project_execution_audit
            DROP CONSTRAINT project_execution_audit_phase_check,
            ADD CHECK (phase IN ('admission', 'reservation', 'staging', 'connection'))
    """)


def downgrade() -> None:
    raise RuntimeError("Execution audit history must be preserved")
