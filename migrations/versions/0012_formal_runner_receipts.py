"""Allow the authenticated formal control stream to record command receipts."""

from alembic import op

revision = "0012_formal_runner_receipts"
down_revision = "0011_execution_connection_audit"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("runner_commands_check", "runner_commands", type_="check")


def downgrade() -> None:
    raise RuntimeError("Formal command receipts must be preserved")
