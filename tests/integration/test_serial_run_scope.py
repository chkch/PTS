"""One run's stop scope cannot mix serial and nonserial shard lifecycles."""

from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest
import test_serial_plan_reservation as reservation_tests
from pts_platform.leases import LeaseKey, Resources
from pts_platform.leases.models import LeaseError
from pts_platform.leases.plan import DatasetExecutionAdmissionRequest
from pts_platform.scheduler import prepare_dataset_shard, reserve_dataset_plan

jobs = reservation_tests.jobs
deployment = reservation_tests.deployment
serial_reservation = reservation_tests.serial_reservation


def reserve(item, kind, *, shard, run="shared-run", attempt=1):
    args = dict(
        key=LeaseKey(project_id="p1", run_id=run, shard_id=shard, attempt=attempt),
        node_id="n",
        resources=Resources(
            cpu_millicores=100, memory_bytes=67108864, file_descriptors=10, connections=1
        ),
        ttl_seconds=30,
        rows=1,
    )
    if kind == "unbound":
        return prepare_dataset_shard(
            item["data"], item["ledger"], "p1", item["plan"].dataset, **args
        ).lease
    submission = (
        item["request"]
        if kind == "serial"
        else DatasetExecutionAdmissionRequest.model_validate(
            {key: value for key, value in item["body"].items() if key != "rows"}
        )
    )
    return reserve_dataset_plan(item["data"], item["ledger"], "operator", submission, **args).lease


@pytest.mark.parametrize(
    "first,second",
    [
        ("serial", "published"),
        ("published", "serial"),
        ("serial", "unbound"),
        ("unbound", "serial"),
    ],
)
@pytest.mark.parametrize("history", [False, True])
def test_cross_kind_run_scope_rejected_without_consuming_more_resources(
    serial_reservation, first, second, history
):
    item = serial_reservation
    grant = reserve(item, first, shard="first")
    if history:
        with psycopg.connect(item["dsn"]) as db:
            db.execute("UPDATE resource_leases SET expires_at=now()-interval '6 seconds'")
    if history:
        assert item["ledger"].reap_expired(grant.key, grant.fencing_token).status == "expired"
    before = reservation_tests.counts(item["dsn"])
    with pytest.raises(LeaseError, match="RESERVATION_CONFLICT"):
        reserve(item, second, shard="second", attempt=2 if history else 1)
    assert reservation_tests.counts(item["dsn"]) == before
    if not history:
        assert reserve(item, first, shard="first") == grant


def test_cross_kind_parallel_reservations_have_one_winner(serial_reservation):
    item = serial_reservation

    def attempt(kind):
        try:
            return reserve(item, kind, shard=kind)
        except LeaseError as exc:
            assert exc.code == "RESERVATION_CONFLICT"
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = tuple(pool.map(attempt, ("serial", "published")))
    assert sum(result is not None for result in results) == 1
    assert reservation_tests.counts(item["dsn"]) == (1, 1, 1, 1)


@pytest.mark.parametrize("kind", ["serial", "published", "unbound"])
def test_same_kind_shards_and_separate_run_remain_available(serial_reservation, kind):
    item = serial_reservation
    a = reserve(item, kind, shard="a")
    b = reserve(item, kind, shard="b")
    other = reserve(
        item, "published" if kind == "serial" else "serial", shard="a", run="separate-run"
    )
    assert len({a.fencing_token, b.fencing_token, other.fencing_token}) == 3
    assert (a.allocation.start_row, b.allocation.start_row, other.allocation.start_row) == (0, 1, 2)
