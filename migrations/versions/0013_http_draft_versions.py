"""Persist immutable HTTP drafts shared by control-plane replicas."""

from alembic import op

revision = "0013_http_draft_versions"
down_revision = "0012_formal_runner_receipts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE http_draft_versions (
            project_id TEXT NOT NULL,
            request_id TEXT NOT NULL,
            version TEXT NOT NULL,
            content_sha256 TEXT NOT NULL,
            content BYTEA NOT NULL,
            PRIMARY KEY (project_id, request_id, version)
        )
    """)


def downgrade() -> None:
    raise RuntimeError("Saved HTTP draft versions must be preserved")
