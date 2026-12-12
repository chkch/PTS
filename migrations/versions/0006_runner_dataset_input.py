"""Persist the read policy with the fenced dataset allocation."""

from alembic import op

revision = "0006_runner_dataset_input"
down_revision = "0005_parameter_dataset_versions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE dataset_allocations ADD COLUMN read_policy JSONB")


def downgrade() -> None:
    raise RuntimeError("Persisted Runner dataset inputs must be preserved")
