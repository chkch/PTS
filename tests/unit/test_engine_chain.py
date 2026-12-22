"""Order chain: configuration, script compilation, per-step collection and the verdict."""

import json
import re
from datetime import UTC, datetime, timedelta

import pytest
from pts_platform.engines.chain import (
    ChainSpec,
    collect_chain_metrics,
    compile_chain,
    conversion,
    judge_chain,
    wilson_interval,
)
from pts_platform.engines.load import HttpFaults
from pts_platform.metrics import FAIL, PASS, Recorder

T0 = datetime(2026, 1, 1, tzinfo=UTC)
URL = "http://127.0.0.1:19001"


def spec(**changes):
    return ChainSpec(
        **(dict(url=URL, namespace="chain-1", rate_chains_per_s=2, duration_seconds=20) | changes)
    )


def point(metric, at, value, tags=None):
    return {
        "type": "Point",
        "metric": metric,
        "data": {"time": at.isoformat(), "value": value, "tags": tags or {}},
    }


def request(step, outcome, result, start, duration_ms=5):
    """The three points one request of a step leaves: start, completion and result."""
    return (
        point("pts_http_start", start, 1, {"step": step}),
        point(
            "pts_http_complete",
            start + timedelta(milliseconds=duration_ms),
            duration_ms * 1000,
            {"step": step, "outcome": outcome, "answered": "1"},
        ),
        point(
            "pts_http_result",
            start + timedelta(milliseconds=duration_ms),
            1,
            {"step": step, "result": result},
        ),
    )


def chain(at, business_failure=False):
    """One chain that logs in and orders; with a business failure it stops after the order."""
    points = [point("pts_chain_start", at, 1)]
    points += request("login", "success", "status:200", at)
    points += request(
        "order",
        "biz_failed" if business_failure else "success",
        "status:200",
        at + timedelta(milliseconds=6),
    )
    if business_failure:
        return (
            *points,
            point(
                "pts_chain_complete", at + timedelta(milliseconds=12), 12000, {"outcome": "failed"}
            ),
        )
    points += request("query", "success", "status:200", at + timedelta(milliseconds=12))
    points += request("cancel", "success", "status:200", at + timedelta(milliseconds=18))
    return (
        *points,
        point("pts_chain_complete", at + timedelta(milliseconds=24), 24000, {"outcome": "success"}),
    )


def content(*points):
    return "".join(json.dumps(item) + "\n" for item in points)


def summary(requests, iterations, dropped=0):
    return {"engine": "k6", "requests": requests, "dropped": dropped, "iterations": iterations}


def collect(tmp_path, points, engine_summary):
    path = tmp_path / "telemetry.jsonl"
    path.write_text(content(*points))
    ids = dict(project_id="p", run_id="r", workload_id="w", shard_id="s", attempt=1)
    return collect_chain_metrics(
        path, Recorder(**ids), Recorder(**ids), "order_chain", summary=engine_summary
    )


def truth(chains, failed_orders=0):
    """Mock counts for `chains` chains of which `failed_orders` stop after the order."""
    answered = chains - failed_orders
    return {
        "chain": {
            "received": {"login": chains, "order": chains, "query": answered, "cancel": answered},
            "answered": {"login": chains, "order": answered, "query": answered, "cancel": answered},
            "bad_credentials": 0,
            "unauthorized": 0,
            "not_found": 0,
            "biz_error": failed_orders,
            "already_cancelled": 0,
            "auth_fault": 0,
        }
    }


def steady_points(chains_per_second=2, seconds=20):
    """Chains at a fixed rate over whole seconds, each 400 ms after the previous one."""
    return [
        item
        for index in range(chains_per_second * seconds)
        for item in chain(T0 + timedelta(milliseconds=100 + index * 1000 / chains_per_second))
    ]


def test_chain_spec_keeps_to_the_loopback_mock_and_its_own_faults():
    assert spec().rate_chains_per_s == 2
    for changes in (
        {"url": "http://example.com"},
        {"url": "http://127.0.0.1:22"},
        {"url": URL + "/v1"},
        {"namespace": "Bad"},
        {"rate_chains_per_s": 126},
        {"warmup_seconds": 20},
        # The echo faults never see a chain request.
        {"faults": HttpFaults(error_every=2)},
        {"faults": HttpFaults(delay_ms=5)},
    ):
        with pytest.raises(ValueError):
            spec(**changes)
    assert spec(faults=HttpFaults(biz_error_every=4)).faults.biz_error_every == 4


def funnel_points(failures):
    """Forty chains at two per second; the first `failures` of them fail at the order."""
    return [
        item
        for index in range(40)
        for item in chain(
            T0 + timedelta(milliseconds=100 + index * 500), business_failure=index < failures
        )
    ]


def test_wilson_interval_and_conversion_describe_the_funnel(tmp_path):
    # 250 failures of 1000 attempts at 99.9 %: the interval is a few points wide.
    low, high = wilson_interval(250, 1000)
    assert low < 0.25 < high and high - low < 0.09
    # No failure at all still leaves a small upper bound.
    low, high = wilson_interval(0, 1000)
    assert low == 0.0 and 0 < high < 0.02
    # The conversion of a step is its successes over the requests that entered it.
    run = collect(tmp_path, funnel_points(1), summary(requests=158, iterations=40))
    assert conversion(run.steps)["order"] == {"entered": 40, "success": 39, "rate": 39 / 40}


def test_invalid_wilson_samples_cannot_produce_an_estimate():
    for failures, trials in [(0, 0), (-1, 3), (4, 3), (True, 2)]:
        with pytest.raises(ValueError):
            wilson_interval(failures, trials)
    assert wilson_interval(0, 1)[0] == 0
    assert wilson_interval(3, 3)[1] == 1


def test_seeded_failure_rate_must_fit_its_confidence_interval(tmp_path):
    # Ten of forty orders fail: a configured 25 % lies in the interval of that share,
    # a configured 5 % does not.
    run = collect(tmp_path, funnel_points(10), summary(requests=140, iterations=40))
    counted = truth(40, failed_orders=10)
    passing = judge_chain(spec(faults=HttpFaults(biz_error_rate_bp=2500)), run, counted)
    assert (passing.verdict, passing.reason) == (PASS, None)
    assert passing.funnel["order_failure"]["observed"] == 0.25
    off = judge_chain(spec(faults=HttpFaults(biz_error_rate_bp=500)), run, counted)
    assert (off.verdict, off.reason) == (FAIL, "FUNNEL_ESTIMATE")
    assert off.funnel["conversion"]["query"] == {"entered": 30, "success": 30, "rate": 1.0}
    with pytest.raises(ValueError):
        spec(faults=HttpFaults(biz_error_rate_bp=10_001))


def test_common_headers_are_inherited_overridden_and_dropped():
    inherited = spec(
        headers={"X-Tenant": "demo", "X-Trace": "chain"},
        step_headers={"query": {"x-trace": None}, "cancel": {"X-TRACE": "cancel"}},
    )
    assert inherited.header_plan == {
        "login": {"X-Tenant": True, "X-Trace": True},
        "order": {"X-Tenant": True, "X-Trace": True},
        "query": {"X-Tenant": True, "X-Trace": False},
        "cancel": {"X-Tenant": True, "X-Trace": True},
    }
    # Names are case-insensitive, so dropping by another spelling works.
    source = compile_chain(inherited).source
    config = json.loads(re.search(r"const CONFIG = (.+);", source)[1])
    assert config["stepHeaders"] == {
        "login": {"X-Tenant": "demo", "X-Trace": "chain"},
        "order": {"X-Tenant": "demo", "X-Trace": "chain"},
        "query": {"X-Tenant": "demo"},
        "cancel": {"X-Tenant": "demo", "X-Trace": "cancel"},
    }
    assert "Object.assign({}, CONFIG.stepHeaders[step], headers)" in source
    # The engine's own headers, two spellings of one name, bad names and line breaks are refused.
    for changes in (
        {"headers": {"Authorization": "x"}},
        {"headers": {"X-Tenant": "a", "x-tenant": "b"}},
        {"headers": {"X Tenant": "a"}},
        {"headers": {"__proto__": "special"}},
        {"step_headers": {"query": {"x-API-key": None}}},
        {"headers": {"X-Tenant": "a\r\nb"}},
        {"step_headers": {"checkout": {"X-Trace": None}}},
    ):
        with pytest.raises(ValueError):
            spec(**changes)


def test_inherited_headers_are_judged_from_the_mock_counts(tmp_path):
    inherited = spec(
        headers={"X-Tenant": "demo", "X-Trace": "chain"},
        step_headers={"query": {"X-Trace": None}},
        faults=HttpFaults(watch_headers=("X-Tenant", "X-Trace")),
    )
    run = collect(tmp_path, steady_points(), summary(requests=160, iterations=40))
    counted = truth(40)
    counted["chain"]["headers"] = {
        "login": {"X-Tenant": 40, "X-Trace": 40},
        "order": {"X-Tenant": 40, "X-Trace": 40},
        "query": {"X-Tenant": 40, "X-Trace": 0},
        "cancel": {"X-Tenant": 40, "X-Trace": 40},
    }
    assert judge_chain(inherited, run, counted).verdict is PASS
    # A header reaching a step that should have dropped it, or missing from one that sends
    # it, breaks the inheritance; a header the Mock did not count cannot be checked.
    for query, reason in (
        ({"X-Tenant": 40, "X-Trace": 40}, "HEADER_INHERITANCE"),
        ({"X-Tenant": 39, "X-Trace": 0}, "HEADER_INHERITANCE"),
        ({"X-Tenant": 40}, "MOCK_COUNT_MISMATCH"),
    ):
        counted["chain"]["headers"]["query"] = query
        assert judge_chain(inherited, run, counted).reason == reason


def test_compile_sends_the_credential_in_the_configured_auth_mode():
    bearer = compile_chain(spec(faults=HttpFaults(auth_mode="jwt"))).source
    assert '"authMode": "jwt"' in bearer
    assert "{Authorization: 'Bearer ' + login.token}" in bearer
    key = compile_chain(spec(faults=HttpFaults(auth_mode="apikey"))).source
    assert "{'X-API-Key': login.token}" in key
    with pytest.raises(ValueError):
        spec(faults=HttpFaults(auth_mode="basic"))


def test_compile_chains_login_order_query_and_cancel_with_the_token_and_order_id():
    source = compile_chain(
        spec(rate_chains_per_s=50, duration_seconds=9, pre_allocated_vus=4, max_vus=9)
    ).source
    assert re.search(r"rate:50,\s*timeUnit:'1s',\s*duration:'9s'", source)
    assert re.search(r"preAllocatedVUs:4,\s*maxVUs:9", source)
    assert "'/v1/login?namespace=' + CONFIG.namespace" in source
    assert "'/v1/orders?namespace=' + CONFIG.namespace" in source
    assert "path + '?namespace=' + CONFIG.namespace" in source
    assert "path + '/cancel?namespace=' + CONFIG.namespace" in source
    # The token of the login authorizes every later step; the order id names the order.
    assert "{Authorization: 'Bearer ' + login.token}" in source
    assert "'/v1/orders/' + order.orderId" in source
    # A success is an HTTP 200 with business code 0; anything else fails the step.
    assert "response.status === 200 && payload !== null && payload.code === 0" in source
    # The chain's duration goes to the transaction in microseconds, like every request.
    assert "chainCompleted.add(Math.round((Date.now() - at) * 1000), {outcome})" in source
    assert "__" not in source


def test_steps_and_the_chain_are_collected_from_the_same_samples(tmp_path):
    points = (*chain(T0), *chain(T0 + timedelta(milliseconds=500), business_failure=True))
    run = collect(tmp_path, points, summary(requests=6, iterations=2))
    assert run.incomplete is False and run.logins == 2
    assert [
        (step, run.steps[step].sent, run.steps[step].success, run.steps[step].biz_failed)
        for step in run.steps
    ] == [
        ("login", 2, 2, 0),
        ("order", 2, 1, 1),
        ("query", 1, 1, 0),
        ("cancel", 1, 1, 0),
    ]
    assert run.steps["order"].results == {"status:200": 2}
    assert (run.metrics.sent, run.metrics.completed, run.metrics.success, run.metrics.failed) == (
        6,
        6,
        5,
        1,
    )
    # The chain is one transaction: two started, one successful and one failed.
    assert (run.transactions.sent, run.transactions.completed) == (2, 2)
    assert (run.transactions.success, run.transactions.failed) == (1, 1)
    assert (run.chain_success_us, run.chain_failed_us) == ((24000,), (12000,))
    # A sample file that disagrees with the engine's own summary is incomplete.
    assert collect(tmp_path, points, summary(requests=5, iterations=2)).incomplete is True
    assert collect(tmp_path, points, summary(requests=6, iterations=3)).incomplete is True


def test_verdict_passes_when_mock_and_client_agree_on_every_step(tmp_path):
    points = steady_points()
    run = collect(tmp_path, points, summary(requests=160, iterations=40))
    verdict = judge_chain(spec(), run, truth(40))
    assert (verdict.verdict, verdict.reason, verdict.chains_per_s) == (PASS, None, 2.0)
    # The Mock must have received every request and answered every one the client counted.
    short = truth(40)
    short["chain"]["received"]["order"] = 39
    assert judge_chain(spec(), run, short).reason == "MOCK_COUNT_MISMATCH"
    # A chain that goes on past a failed step breaks the chain.
    broken = [*points, *request("order", "success", "status:200", T0 + timedelta(seconds=1))]
    run = collect(tmp_path, broken, summary(requests=161, iterations=40))
    # The Mock saw the stray order too; the counts agree and only the chain is broken.
    stray = truth(40)
    stray["chain"]["received"]["order"] = stray["chain"]["answered"]["order"] = 41
    assert judge_chain(spec(), run, stray).reason == "CHAIN_BROKEN"
    # Every injected business failure must be seen once, and end its chain.
    faulty = [*points[14:], *chain(T0, business_failure=True)]
    run = collect(tmp_path, faulty, summary(requests=158, iterations=40))
    expected_fault = HttpFaults(biz_error_every=40)
    assert judge_chain(spec(faults=expected_fault), run, truth(40, failed_orders=1)).verdict is PASS
    assert judge_chain(spec(), run, truth(40, failed_orders=1)).reason == "FAULT_COUNT_MISMATCH"
    # The Mock not counting the business failure the client saw is a fault-count mismatch.
    uncounted = truth(40, failed_orders=1)
    uncounted["chain"]["biz_error"] = 0
    assert judge_chain(spec(faults=expected_fault), run, uncounted).reason == "FAULT_COUNT_MISMATCH"
    # A refusal the Mock did not inject means the client sent the wrong credential.
    refused = truth(40, failed_orders=1)
    refused["chain"]["unauthorized"] = 2
    assert judge_chain(spec(faults=expected_fault), run, refused).reason == "FAULT_COUNT_MISMATCH"
    # Fewer chains per second than configured, or dropped iterations, fail the gate.
    assert (
        judge_chain(
            spec(rate_chains_per_s=50, faults=expected_fault), run, truth(40, failed_orders=1)
        ).reason
        == "RATE_DEVIATION"
    )
    dropped = collect(
        tmp_path, (*points, point("dropped_iterations", T0, 1)), summary(160, 40, dropped=1)
    )
    assert judge_chain(spec(), dropped, truth(40)).reason == "DROPPED_ITERATIONS"
    # Without a steady window or without the Mock's counts nothing can be decided.
    brief = collect(tmp_path, steady_points(seconds=8), summary(requests=64, iterations=16))
    assert judge_chain(spec(), brief, truth(16)).reason == "STEADY_WINDOW_TOO_SHORT"
    assert judge_chain(spec(), run, None).reason == "MOCK_TRUTH_MISSING"
    assert (
        judge_chain(spec(), collect(tmp_path, points, summary(159, 40)), truth(40)).reason
        == "METRICS_INCOMPLETE"
    )


def test_a_chain_over_tls_needs_the_mock_authority_and_its_tls_counts(tmp_path):
    from pts_platform.engines.chain import run_chain

    secure = spec(url=URL.replace("http://", "https://"))
    assert secure.tls and not spec().tls
    assert '"base": "https://127.0.0.1:19001"' in compile_chain(secure).source
    recorder = Recorder(project_id="p", run_id="r", workload_id="w", shard_id="s", attempt=1)
    with pytest.raises(ValueError, match="TLS_AUTHORITY_REQUIRED"):
        run_chain(secure, fake_k6(tmp_path), tmp_path / "work", recorder, recorder)
    assert not (tmp_path / "work").exists()
    run = collect(tmp_path, steady_points(), summary(requests=160, iterations=40))
    # A Mock without TLS counts cannot confirm a TLS run, nor TLS counts a plaintext one.
    over_tls = truth(40) | {
        "tls": {"business_requests": 160, "handshakes": 2, "requests": {"1.3": 160}}
    }
    assert judge_chain(secure, run, over_tls).verdict is PASS
    assert judge_chain(secure, run, truth(40)).reason == "TLS_TRUTH_MISMATCH"
    assert judge_chain(spec(), run, over_tls).reason == "TLS_TRUTH_MISMATCH"


def fake_k6(tmp_path):
    """A stand-in that answers the version check of the engine and nothing else."""
    binary = tmp_path / "k6"
    binary.write_text("#!/usr/bin/env python3\nimport sys\nprint('k6 2.4.0')\nsys.exit(0)\n")
    binary.chmod(0o755)
    return binary


@pytest.mark.parametrize("defect", ["start", "request", "result", "step", "dropped", "status"])
def test_funnel_requires_every_result_and_transaction_start(tmp_path, defect):
    from pts_platform.metrics import aggregate

    points = list(chain(T0))
    engine = summary(4, 1)
    if defect == "start":
        points.pop(0)
    elif defect == "request":
        points[1]["data"]["value"] = 2
    elif defect == "result":
        points.pop(3)
    elif defect == "step":
        points[3]["data"]["tags"]["step"] = "query"
    elif defect == "dropped":
        engine["dropped"] = 1
    else:
        points[3]["data"]["tags"]["result"] = "status:500"
    run = collect(tmp_path, points, engine)
    assert run.incomplete and run.metrics.incomplete and run.transactions.incomplete
    assert aggregate(run.batches).incomplete and aggregate(run.transaction_batches).incomplete


def test_drop_is_one_missed_transaction_not_a_business_request(tmp_path):
    points = [*chain(T0), point("dropped_iterations", T0, 3)]
    run = collect(tmp_path, points, summary(4, 1, dropped=3))
    assert not run.incomplete
    assert (run.transactions.scheduled, run.transactions.sent, run.transactions.dropped) == (
        4,
        1,
        3,
    )
    assert (run.metrics.scheduled, run.metrics.sent, run.metrics.dropped) == (4, 4, 0)


def test_missing_truth_or_unapplied_chain_fault_cannot_pass(tmp_path):
    run = collect(tmp_path, steady_points(), summary(160, 40))
    for field in ("received", "answered", "biz_error", "unauthorized", "auth_fault"):
        counts = truth(40)
        del counts["chain"][field]
        assert judge_chain(spec(), run, counts).reason == "MOCK_COUNT_MISMATCH"
    for faults in (HttpFaults(auth_mode="jwt", auth_fault_every=4), HttpFaults(biz_error_every=4)):
        assert judge_chain(spec(faults=faults), run, truth(40)).reason == "FAULT_COUNT_MISMATCH"


def test_funnel_estimate_excludes_deterministic_order_failures(tmp_path):
    # Twenty orders are deliberately refused, and five of the other twenty fail at random.
    run = collect(tmp_path, funnel_points(25), summary(requests=110, iterations=40))
    faults = HttpFaults(biz_error_every=2, biz_error_rate_bp=2500)
    result = judge_chain(spec(faults=faults), run, truth(40, failed_orders=25))
    assert result.verdict is PASS
    assert result.funnel["order_failure"]["observed"] == 0.25
    assert result.funnel["order_failure"]["attempts"] == 20
    assert result.funnel["order_failure"]["failures"] == 5


def test_a_broken_login_cannot_pass_even_when_the_mock_confirms_the_failure(tmp_path):
    points = [
        *steady_points()[14:],
        point("pts_chain_start", T0, 1),
        *request("login", "failed", "status:401", T0),
        point("pts_chain_complete", T0 + timedelta(milliseconds=5), 5000, {"outcome": "failed"}),
    ]
    run = collect(tmp_path, points, summary(requests=157, iterations=40))
    counts = truth(39)
    counts["chain"]["received"]["login"] = 40
    counts["chain"]["bad_credentials"] = 1
    assert not run.incomplete
    assert judge_chain(spec(), run, counts).verdict == FAIL
