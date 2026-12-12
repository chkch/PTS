"""Persist immutable parameter files shared by control-plane replicas."""

from alembic import op

revision = "0005_parameter_dataset_versions"
down_revision = "0004_runner_commands"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE parameter_dataset_versions (
            project_id TEXT NOT NULL,
            dataset_id TEXT NOT NULL,
            version TEXT NOT NULL,
            metadata TEXT NOT NULL,
            content BYTEA NOT NULL,
            PRIMARY KEY (project_id, dataset_id, version)
        )
    """)


def downgrade() -> None:
    raise RuntimeError("Published parameter dataset versions must be preserved")
