"""Real PG/CH result reads with controlled completion records, separate from E2E."""

import os
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

import clickhouse_connect
import psycopg
import pytest
import test_http_jobs as job_tests
import test_runtime_access as access_tests
from fastapi.testclient import TestClient
from pts_platform.ingest import IngestScope, TelemetryIngest
from pts_platform.metrics.recorder import Recorder
from pts_platform.runtime import app_from_environment
from test_runtime_access import bearer

jobs = job_tests.jobs
deployment = access_tests.deployment
pytestmark = pytest.mark.skipif(
    not os.getenv("PTS_TEST_CLICKHOUSE_DSN"), reason="Real ClickHouse required"
)
PATH = "/api/v1/projects/p1/runs/result-job"


@pytest.fixture
def results(jobs, tmp_path):
    dsn, tokens, _, _, body, _ = jobs
    base = os.environ["PTS_TEST_CLICKHOUSE_DSN"]
    name = "results_" + uuid4().hex
    with clickhouse_connect.get_client(dsn=base, autogenerate_session_id=False) as admin:
        admin.command(f"CREATE DATABASE {name}")
        try:
            url = urlsplit(base)
            ch_dsn = urlunsplit(url._replace(path="/" + name))
            with clickhouse_connect.get_client(dsn=ch_dsn, autogenerate_session_id=False) as ch:
                ingest = TelemetryIngest(ch)
                ingest.initialize()
                source = {
                    "PTS_POSTGRES_DSN": dsn,
                    "PTS_CLICKHOUSE_DSN": ch_dsn,
                    "PTS_PROJECT_MEMBERS_FILE": str(tmp_path / "members.json"),
                    "PTS_RUN_PLACEMENTS_FILE": str(tmp_path / "placements.json"),
                }
                with TestClient(app_from_environment(source)) as api:
                    response = api.put(PATH, headers=bearer(tokens), json=body)
                    assert response.status_code == 202, response.text
                    yield dsn, tokens, api, ingest, ch
        finally:
            admin.command(f"DROP DATABASE IF EXISTS {name} SYNC")


def batch_for(count=2, *, failed=False, incomplete=False, shard="http"):
    recorder = Recorder(
        project_id="p1", run_id="result-job", workload_id="http", shard_id=shard, attempt=1
    )
    now = datetime.now(UTC)
    for index in range(count):
        recorder.record_scheduled(now, "request")
        recorder.record_sent(now, "request")
        recorder.record_completed(
            now, "request", "failed" if failed and index == 0 else "success", 1234
        )
    if incomplete:
        recorder.mark_incomplete()
    return recorder.flush_before(now.replace(microsecond=0) + timedelta(seconds=1))


def put_batch(ingest, batch):
    scope = IngestScope(project_id="p1", run_id="result-job", workload_id="http")
    ingest.accept(scope, b"[" + batch.model_dump_json().encode() + b"]")


def complete_pg(dsn, exhaustion="stop_run"):
    # Only this fixture sets completion records; production confirms over node-bound mTLS.
    with psycopg.connect(dsn) as db:
        db.execute(
            "UPDATE resource_leases SET status='stopped', closed_at=clock_timestamp(), "
            "dataset_exhaustion=%s",
            (exhaustion,),
        )


@pytest.mark.parametrize(
    "scenario,expected",
    [
        ("complete", "PASS"),
        ("missing", "INCONCLUSIVE"),
        ("partial", "INCONCLUSIVE"),
        ("incomplete", "INCONCLUSIVE"),
        ("failure", "FAIL"),
        ("not-exhausted", "INCONCLUSIVE"),
        ("duplicate", "PASS"),
    ],
)
def test_pg_and_clickhouse_jointly_determine_execution_result(results, scenario, expected):
    dsn, tokens, api, ingest, _ = results
    complete_pg(dsn, None if scenario in ("not-exhausted", "failure") else "stop_run")
    if scenario != "missing":
        batch = batch_for(
            1 if scenario == "partial" else 2,
            failed=scenario == "failure",
            incomplete=scenario == "incomplete",
        )
        put_batch(ingest, batch)
        if scenario == "duplicate":
            put_batch(ingest, batch)
    response = api.get(PATH + "/result", headers=bearer(tokens, "editor"))
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["result"] == expected and result["expected_rows"] == 2
    assert response.headers["cache-control"] == "no-store"
    assert api.get(PATH, headers=bearer(tokens)).json()["result"] == expected
    assert "example.test" not in response.text and "private" not in response.text
    assert result["metrics"]["completed"] == (
        0 if scenario == "missing" else 1 if scenario == "partial" else 2
    )


def test_ack_with_full_metrics_still_waits_for_trusted_stop(results):
    dsn, tokens, api, ingest, _ = results
    put_batch(ingest, batch_for())
    with psycopg.connect(dsn) as db:
        db.execute(
            "INSERT INTO runner_commands (event_id,node_id,formal,acknowledged_at) "
            "SELECT event_id,'n',true,clock_timestamp() FROM outbox_events "
            "WHERE event_type='formal_reserved'"
        )
    assert api.get(PATH, headers=bearer(tokens)).json()["state"] == "acknowledged"
    assert api.get(PATH + "/result", headers=bearer(tokens)).json()["result"] == "PENDING"
    with psycopg.connect(dsn) as db:
        db.execute("UPDATE resource_leases SET expires_at=clock_timestamp()-interval '1 second'")
    result = api.get(PATH + "/result", headers=bearer(tokens)).json()
    assert result["result"] == "INCONCLUSIVE" and result["reason"] == "STOP_UNCONFIRMED"


@pytest.mark.parametrize(
    "damage,code",
    [
        ("producer", "RUN_METRICS_UNAVAILABLE"),
        ("plan", "RUN_PLAN_INVALID"),
        ("storage", "RUN_METRICS_UNAVAILABLE"),
    ],
)
def test_conflicted_or_unavailable_data_is_fixed_503_not_zero_success(results, damage, code):
    dsn, tokens, api, ingest, ch = results
    complete_pg(dsn)
    put_batch(ingest, batch_for(shard="foreign" if damage == "producer" else "http"))
    if damage == "plan":
        with psycopg.connect(dsn) as db:
            db.execute("UPDATE dataset_execution_plans SET plan_sha256=%s", ("0" * 64,))
    if damage == "storage":
        ch.command("RENAME TABLE perf_metric_batches TO saved_batches")
    try:
        response = api.get(PATH + "/result", headers=bearer(tokens))
        assert response.status_code == 503
        assert response.json() == {"detail": {"code": code}}
    finally:
        if damage == "storage":
            ch.command("RENAME TABLE saved_batches TO perf_metric_batches")


def test_result_project_authorization_and_unknown_run(results):
    _, tokens, api, _, _ = results
    assert api.get(PATH + "/result").status_code == 401
    assert api.get(PATH + "/result", headers=bearer(tokens, "other")).status_code == 403
    assert (
        api.get(
            PATH.replace("result-job", "unknown") + "/result", headers=bearer(tokens)
        ).status_code
        == 404
    )


def test_acceptance_does_not_query_failed_reporting_dependency(results, jobs):
    _, tokens, api, _, _ = results

    def unavailable(*_):
        raise RuntimeError("private-driver-password")

    api.app.state.run_service.configure_results(unavailable)
    # PG acceptance succeeds for another run despite the failed reporter.
    accepted = api.put(
        PATH.replace("result-job", "another-job"), headers=bearer(tokens), json=jobs[4]
    )
    assert accepted.status_code == 202
    assert api.get(PATH, headers=bearer(tokens)).status_code == 200
    response = api.get(PATH + "/result", headers=bearer(tokens))
    assert response.status_code == 503 and "private-driver-password" not in response.text


def test_blocked_metadata_read_times_out_and_recovers_without_fake_result(results):
    dsn, tokens, api, _, _ = results
    with psycopg.connect(dsn) as blocker:
        blocker.execute("LOCK TABLE resource_leases IN ACCESS EXCLUSIVE MODE")
        response = api.get(PATH + "/result", headers=bearer(tokens))
        assert response.status_code == 503
        assert response.json() == {"detail": {"code": "RUN_STORAGE_UNAVAILABLE"}}
    response = api.get(PATH + "/result", headers=bearer(tokens))
    assert response.status_code == 200 and response.json()["result"] == "PENDING"
