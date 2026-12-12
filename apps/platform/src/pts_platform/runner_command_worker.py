"""Poll the PostgreSQL Outbox and stage durable Runner lease notifications."""

import logging
import math
import os
import signal
from functools import partial
from threading import Event

import psycopg

from pts_platform.leases import PostgresLeaseStore
from pts_platform.project_membership import MemberCatalogUnavailable, execution_member_roles

logger = logging.getLogger(__name__)


def run_worker(store: PostgresLeaseStore, stop: Event, *, poll_interval: float = 0.25) -> None:
    if not math.isfinite(poll_interval) or poll_interval <= 0:
        raise ValueError("poll_interval must be positive and finite")
    while not stop.is_set():
        try:
            outcome = store.deliver_runner_command()
            reclaimed = store.reap_next_dataset_lease()
        except psycopg.OperationalError:
            logger.warning("PostgreSQL temporarily unavailable during Runner command delivery")
            stop.wait(max(1.0, poll_interval))
        except MemberCatalogUnavailable:
            logger.warning("Project member catalog unavailable during formal command staging")
            stop.wait(max(1.0, poll_interval))
        else:
            if outcome == "empty" and not reclaimed:
                stop.wait(poll_interval)


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    members_file = os.getenv("PTS_PROJECT_MEMBERS_FILE")
    catalog = partial(execution_member_roles, members_file) if members_file else None
    store = PostgresLeaseStore(os.environ["PTS_POSTGRES_DSN"], execution_members=catalog)
    try:
        run_worker(store, Event())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
