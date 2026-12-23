"""Persist scheduled run scopes, verified exhaustion, and Runner stop requests."""

from alembic import op

revision = "0007_dataset_exhaustion"
down_revision = "0006_runner_dataset_input"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE scheduled_chains (
            project_id TEXT NOT NULL,
            chain_id TEXT NOT NULL,
            stopped BOOLEAN NOT NULL DEFAULT false,
            PRIMARY KEY (project_id, chain_id)
        )
    """)
    op.execute("""
        CREATE TABLE scheduled_runs (
            project_id TEXT NOT NULL,
            run_id TEXT NOT NULL,
            chain_id TEXT,
            stopped BOOLEAN NOT NULL DEFAULT false,
            PRIMARY KEY (project_id, run_id),
            FOREIGN KEY (project_id, chain_id) REFERENCES scheduled_chains
        )
    """)
    op.execute("""
        INSERT INTO scheduled_runs (project_id, run_id)
        SELECT DISTINCT project_id, run_id FROM lease_shards
    """)
    op.execute("""
        ALTER TABLE lease_shards ADD FOREIGN KEY (project_id, run_id) REFERENCES scheduled_runs
    """)
    op.execute("""
        CREATE INDEX scheduled_chain_runs ON scheduled_runs (project_id, chain_id)
        WHERE chain_id IS NOT NULL
    """)
    op.execute("""
        ALTER TABLE resource_leases
            ADD COLUMN stop_requested BOOLEAN NOT NULL DEFAULT false,
            ADD COLUMN dataset_exhaustion TEXT CHECK (
                dataset_exhaustion IS NULL
                OR (dataset_exhaustion IN ('stop_run', 'stop_chain') AND status = 'stopped')
            )
    """)
    op.execute("""
        ALTER TABLE outbox_events
            DROP CONSTRAINT outbox_events_event_type_check,
            ADD CHECK (event_type IN ('reserved', 'closed', 'stop_requested'))
    """)


def downgrade() -> None:
    raise RuntimeError("Execution scope and exhaustion history must be preserved")
