"""Initial resource and data lease ledger."""

from alembic import op

revision = "0001_postgres_leases"
down_revision = None
branch_labels = None
depends_on = None

RESOURCES = """
    cpu_millicores BIGINT NOT NULL CHECK (cpu_millicores > 0),
    memory_bytes BIGINT NOT NULL CHECK (memory_bytes > 0),
    file_descriptors BIGINT NOT NULL CHECK (file_descriptors >= 0),
    connections BIGINT NOT NULL CHECK (connections >= 0),
    bandwidth_mbps BIGINT NOT NULL CHECK (bandwidth_mbps >= 0)
"""


def upgrade() -> None:
    op.execute(f"""
        CREATE TABLE resource_host_budgets (
            host_id TEXT PRIMARY KEY,
            {RESOURCES},
            max_active_runs BIGINT NOT NULL CHECK (max_active_runs > 0)
        )
    """)
    op.execute(f"""
        CREATE TABLE runner_nodes (
            node_id TEXT PRIMARY KEY,
            host_id TEXT NOT NULL REFERENCES resource_host_budgets,
            {RESOURCES},
            max_active_runs BIGINT NOT NULL CHECK (max_active_runs > 0),
            UNIQUE (host_id, node_id)
        )
    """)
    op.execute("""
        CREATE TABLE lease_shards (
            project_id TEXT NOT NULL,
            run_id TEXT NOT NULL,
            shard_id TEXT NOT NULL,
            PRIMARY KEY (project_id, run_id, shard_id)
        )
    """)
    op.execute(f"""
        CREATE TABLE resource_leases (
            fencing_token BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            project_id TEXT NOT NULL,
            run_id TEXT NOT NULL,
            shard_id TEXT NOT NULL,
            attempt BIGINT NOT NULL CHECK (attempt > 0),
            request_digest TEXT NOT NULL,
            host_id TEXT NOT NULL,
            node_id TEXT NOT NULL,
            {RESOURCES},
            revision BIGINT NOT NULL DEFAULT 0 CHECK (revision >= 0),
            ttl_seconds INTEGER NOT NULL CHECK (ttl_seconds BETWEEN 1 AND 60),
            expires_at TIMESTAMPTZ NOT NULL,
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'stopped', 'expired')),
            closed_at TIMESTAMPTZ,
            CHECK ((status = 'active') = (closed_at IS NULL)),
            UNIQUE (project_id, run_id, shard_id, attempt),
            UNIQUE (project_id, fencing_token),
            FOREIGN KEY (project_id, run_id, shard_id) REFERENCES lease_shards,
            FOREIGN KEY (host_id, node_id) REFERENCES runner_nodes (host_id, node_id)
        )
    """)
    op.execute("""
        CREATE UNIQUE INDEX lease_active_shard
        ON resource_leases (project_id, run_id, shard_id) WHERE status = 'active'
    """)
    op.execute("""
        CREATE INDEX lease_active_host
        ON resource_leases (host_id, node_id) WHERE status = 'active'
    """)
    op.execute("""
        CREATE INDEX lease_active_expiry
        ON resource_leases (expires_at) WHERE status = 'active'
    """)
    op.execute("""
        CREATE TABLE dataset_versions (
            project_id TEXT NOT NULL,
            dataset_id TEXT NOT NULL,
            version BIGINT NOT NULL CHECK (version > 0),
            content_sha256 TEXT NOT NULL CHECK (content_sha256 ~ '^[a-f0-9]{64}$'),
            schema_sha256 TEXT NOT NULL CHECK (schema_sha256 ~ '^[a-f0-9]{64}$'),
            row_count INTEGER NOT NULL CHECK (row_count BETWEEN 1 AND 100000),
            next_row INTEGER NOT NULL DEFAULT 0 CHECK (next_row BETWEEN 0 AND row_count),
            PRIMARY KEY (project_id, dataset_id, version),
            UNIQUE (project_id, dataset_id, version, content_sha256, schema_sha256, row_count)
        )
    """)
    op.execute("""
        CREATE TABLE dataset_allocations (
            fencing_token BIGINT PRIMARY KEY,
            project_id TEXT NOT NULL,
            dataset_id TEXT NOT NULL,
            version BIGINT NOT NULL,
            content_sha256 TEXT NOT NULL,
            schema_sha256 TEXT NOT NULL,
            row_count INTEGER NOT NULL,
            start_row INTEGER NOT NULL CHECK (start_row >= 0),
            end_row INTEGER NOT NULL CHECK (end_row > start_row AND end_row <= row_count),
            FOREIGN KEY (project_id, fencing_token)
                REFERENCES resource_leases (project_id, fencing_token),
            FOREIGN KEY (project_id, dataset_id, version, content_sha256, schema_sha256, row_count)
                REFERENCES dataset_versions
                    (project_id, dataset_id, version, content_sha256, schema_sha256, row_count)
        )
    """)
    op.execute("""
        CREATE TABLE account_pools (
            project_id TEXT NOT NULL,
            pool_id TEXT NOT NULL,
            PRIMARY KEY (project_id, pool_id)
        )
    """)
    op.execute("""
        CREATE TABLE test_accounts (
            project_id TEXT NOT NULL,
            account_id TEXT NOT NULL,
            pool_id TEXT NOT NULL,
            secret_ref TEXT NOT NULL UNIQUE CHECK (secret_ref <> ''),
            PRIMARY KEY (project_id, account_id),
            FOREIGN KEY (project_id, pool_id) REFERENCES account_pools
        )
    """)
    op.execute("""
        CREATE INDEX account_pool_members ON test_accounts (project_id, pool_id, account_id)
    """)
    op.execute("""
        CREATE TABLE account_leases (
            fencing_token BIGINT NOT NULL,
            project_id TEXT NOT NULL,
            account_id TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'held'
                CHECK (status IN ('held', 'quarantined', 'released')),
            PRIMARY KEY (fencing_token, account_id),
            FOREIGN KEY (project_id, account_id) REFERENCES test_accounts,
            FOREIGN KEY (project_id, fencing_token)
                REFERENCES resource_leases (project_id, fencing_token)
        )
    """)
    op.execute("""
        CREATE UNIQUE INDEX account_exclusive_lease
        ON account_leases (project_id, account_id) WHERE status IN ('held', 'quarantined')
    """)
    op.execute("""
        CREATE TABLE outbox_events (
            event_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            fencing_token BIGINT NOT NULL REFERENCES resource_leases,
            event_type TEXT NOT NULL CHECK (event_type IN ('reserved', 'closed')),
            created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            UNIQUE (fencing_token, event_type)
        )
    """)


def downgrade() -> None:
    raise RuntimeError("Lease history and fencing tokens must be preserved")
