"""Store immutable publication references to saved HTTP drafts."""

from alembic import op

revision = "0014_http_api_publications"
down_revision = "0013_http_draft_versions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE http_api_publications (
            project_id TEXT NOT NULL,
            request_id TEXT NOT NULL,
            version TEXT NOT NULL,
            content_sha256 TEXT NOT NULL,
            content BYTEA NOT NULL,
            PRIMARY KEY (project_id, request_id, version),
            FOREIGN KEY (project_id, request_id, version)
                REFERENCES http_draft_versions (project_id, request_id, version)
        )
    """)


def downgrade() -> None:
    raise RuntimeError("Published HTTP asset references must be preserved")
