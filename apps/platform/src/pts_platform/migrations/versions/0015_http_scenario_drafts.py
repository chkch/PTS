"""Persist immutable serial HTTP scenario drafts shared by control-plane replicas."""

from alembic import op

revision = "0015_http_scenario_drafts"
down_revision = "0014_http_api_publications"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE http_scenario_draft_versions (
            project_id TEXT NOT NULL,
            scenario_id TEXT NOT NULL,
            version TEXT NOT NULL,
            content_sha256 TEXT NOT NULL,
            content BYTEA NOT NULL,
            PRIMARY KEY (project_id, scenario_id, version)
        )
    """)


def downgrade() -> None:
    raise RuntimeError("Saved HTTP scenario draft versions must be preserved")
