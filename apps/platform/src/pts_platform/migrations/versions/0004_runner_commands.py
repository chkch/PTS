"""Stage durable Runner lease notifications from the transactional Outbox."""

from alembic import op

revision = "0004_runner_commands"
down_revision = "0003_outbox_delivery"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE runner_commands (
            event_id BIGINT PRIMARY KEY REFERENCES outbox_events,
            node_id TEXT NOT NULL REFERENCES runner_nodes,
            acknowledged_at TIMESTAMPTZ,
            superseded BOOLEAN NOT NULL DEFAULT false
        )
    """)
    op.execute("""
        CREATE INDEX runner_commands_pending ON runner_commands (node_id, event_id)
        WHERE acknowledged_at IS NULL AND NOT superseded
    """)
    op.execute("""
        INSERT INTO runner_commands (event_id, node_id)
        SELECT e.event_id, l.node_id
        FROM outbox_events e
        JOIN resource_leases l ON l.fencing_token = e.fencing_token
        WHERE e.outcome = 'delivered'
          AND (e.event_type = 'closed'
               OR (l.status = 'active' AND l.expires_at > statement_timestamp()))
    """)


def downgrade() -> None:
    raise RuntimeError("Runner command delivery history must be preserved")
