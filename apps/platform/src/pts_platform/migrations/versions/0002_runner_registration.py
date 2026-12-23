"""Persist registration for provisioned Runner nodes."""

from alembic import op

revision = "0002_runner_registration"
down_revision = "0001_postgres_leases"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE runner_registrations (
            node_id TEXT PRIMARY KEY REFERENCES runner_nodes (node_id),
            node_name TEXT NOT NULL CHECK (char_length(node_name) BETWEEN 1 AND 128),
            agent_version TEXT NOT NULL CHECK (char_length(agent_version) BETWEEN 1 AND 128)
        )
    """)
    op.execute("""
        CREATE INDEX lease_active_runner
        ON resource_leases (node_id, fencing_token) WHERE status = 'active'
    """)


def downgrade() -> None:
    raise RuntimeError("Runner registrations must be preserved")
