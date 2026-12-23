"""Persist internal step identities for existing staged commands."""

from alembic import op

revision = "0016_serial_step_identities"
down_revision = "0015_http_scenario_drafts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE serial_step_identities (
            command_id BIGINT PRIMARY KEY REFERENCES runner_commands (event_id),
            identity JSONB NOT NULL
        )
    """)


def downgrade() -> None:
    raise RuntimeError("Staged step identities must be preserved")
