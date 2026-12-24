"""Persist exact serial transaction progress and one connection permit per step."""

from alembic import op

revision = "0017_serial_execution_progress"
down_revision = "0016_serial_step_identities"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE serial_command_progress (
            command_id BIGINT PRIMARY KEY REFERENCES runner_commands (event_id),
            progress JSONB NOT NULL
        )
    """)
    op.execute("""
        CREATE TABLE serial_step_receipts (
            command_id BIGINT NOT NULL REFERENCES serial_command_progress (command_id),
            row_index BIGINT NOT NULL CHECK (row_index >= 0),
            step_number INTEGER NOT NULL CHECK (step_number BETWEEN 1 AND 100),
            revision BIGINT NOT NULL CHECK (revision >= 0),
            identity JSONB NOT NULL,
            connection_authorized BOOLEAN NOT NULL,
            succeeded BOOLEAN,
            progress JSONB,
            PRIMARY KEY (command_id, row_index, step_number),
            UNIQUE (command_id, revision),
            CHECK ((succeeded IS NULL AND progress IS NULL AND connection_authorized)
                OR (succeeded IS NOT NULL AND progress IS NOT NULL))
        )
    """)
    # Earlier drafts never delivered serial commands to an executing client.
    op.execute("""
        INSERT INTO serial_command_progress (command_id, progress)
        SELECT c.event_id, jsonb_build_object(
            'row_index', d.start_row, 'step_number', 1, 'revision', 0,
            'complete', false, 'failed_transactions', 0
        )
        FROM runner_commands c JOIN outbox_events e USING (event_id)
        JOIN dataset_execution_plans p USING (fencing_token)
        JOIN dataset_allocations d USING (fencing_token)
        WHERE c.formal AND p.plan ->> 'kind' = 'serial'
    """)


def downgrade() -> None:
    raise RuntimeError("Serial execution permits and receipts must be preserved")
