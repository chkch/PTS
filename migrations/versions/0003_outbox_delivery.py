"""Persist delivery state for the lease Outbox."""

from alembic import op

revision = "0003_outbox_delivery"
down_revision = "0002_runner_registration"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE outbox_events
            ADD COLUMN available_at TIMESTAMPTZ NOT NULL DEFAULT statement_timestamp(),
            ADD COLUMN completed_at TIMESTAMPTZ,
            ADD COLUMN outcome TEXT CHECK (outcome IN ('delivered', 'discarded')),
            ADD CHECK ((completed_at IS NULL) = (outcome IS NULL))
    """)
    op.execute("""
        CREATE INDEX outbox_pending_delivery ON outbox_events (available_at, event_id)
        WHERE completed_at IS NULL
    """)


def downgrade() -> None:
    raise RuntimeError("Outbox delivery history must be preserved")
