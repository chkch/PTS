"""Fixed-rate load: script compilation, per-second metrics, steady window and verdict."""

import json
import re
import ssl
from datetime import UTC, datetime, timedelta

import certifi
import pytest
from pts_platform.engines.load import (
    FAIL,
    INCONCLUSIVE,
    PASS,
    HttpFaults,
    LoadSpec,
    collect_load_metrics,
    compile_load,
    judge_load,
    steady_window,
    validate_load_summary,
)
from pts_platform.metrics import Recorder

T0 = datetime(2026, 1, 1, tzinfo=UTC)
URL = "http://127.0.0.1:19001/v1/echo?namespace=load-1"
RESULTS = {
    "success": "status:200",
    "failed": "status:500",
    "timeout": "error:1050",
    "closed": "error:1101",
}
UNANSWERED = ("timeout", "closed")


def spec(**changes):
    return LoadSpec(
        **(dict(url=URL, rate_rps=100, duration_seconds=30, operation="echo") | changes)
    )


def truth(statuses, faults=None, **overrides):
    """Mock counts that agree with the given answers and faults."""
    statuses = dict(statuses)
    faults = dict.fromkeys(("error", "rate_limited", "timeout", "closed"), 0) | (faults or {})
    total = sum(statuses.values()) + faults["timeout"] + faults["closed"]
    return {
        "received": total,
        "completed": total,
        "failed": sum(count for status, count in statuses.items() if int(status) >= 400),
        "statuses": statuses,
        "faults": faults,
    } | overrides


def point(metric, second, value, tags=None, offset_ms=100):
    at = T0 + timedelta(seconds=second, milliseconds=offset_ms)
    return {
        "type": "Point",
        "metric": metric,
        "data": {"time": at.isoformat(), "value": value, "tags": tags or {}},
    }


def flow(second, outcome="success", value=300, offset_ms=100):
    """The three points one request leaves: its start, completion and result.

    A closed connection is a client failure whose result carries the error code instead
    of a status.
    """
    status = "failed" if outcome in {"failed", "closed"} else outcome
    answered = "0" if outcome in UNANSWERED else "1"
    return (
        point("pts_http_start", second, 1, offset_ms=offset_ms),
        point(
            "pts_http_complete",
            second,
            value,
            {"outcome": status, "answered": answered},
            offset_ms + 50,
        ),
        point("pts_http_result", second, 1, {"result": RESULTS[outcome]}, offset_ms + 50),
    )


def lines(*points):
    return "\n".join(json.dumps(item) for item in points) + "\n"


def summary(requests, failed=0, dropped=0, iterations=None):
    # Every started iteration completes one request; dropped iterations never start.
    return {
        "engine": "k6",
        "requests": requests,
        "failed": failed,
        "dropped": dropped,
        "iterations": requests if iterations is None else iterations,
    }


def collect(tmp_path, content, engine_summary):
    path = tmp_path / "telemetry.jsonl"
    path.write_text(content)
    recorder = Recorder(project_id="p", run_id="r", workload_id="w", shard_id="s", attempt=1)
    return collect_load_metrics(path, recorder, "echo", summary=engine_summary)


def test_compile_emits_one_constant_arrival_rate_executor_with_telemetry():
    source = compile_load(
        spec(rate_rps=500, duration_seconds=45, pre_allocated_vus=4, max_vus=9)
    ).source
    assert "executor:'constant-arrival-rate'" in source
    assert re.search(r"rate:500,\s*timeUnit:'1s',\s*duration:'45s'", source)
    assert re.search(r"preAllocatedVUs:4,\s*maxVUs:9", source)
    assert source.count("executor:") == 1
    assert "new Counter('pts_http_start')" in source and "new Trend('pts_http_complete')" in source
    assert "new Counter('pts_http_result')" in source
    assert re.search(r"dropped:\s*data\.metrics\.dropped_iterations", source)
    assert '"url": "http://127.0.0.1:19001/v1/echo?namespace=load-1", "method": "GET"' in source
    assert "__" not in source


def test_post_fault_script_posts_a_body_and_reports_every_result():
    source = compile_load(
        spec(method="POST", faults=HttpFaults(close_every=10, timeout_every=5))
    ).source
    assert "http.post(CONFIG.url, '{\"n\":1}', params)" in source
    # An answered request reports its status, an unanswered one the client's error code, and
    # its completion point says which of the two it is.
    assert "answered ? 'status:' + response.status : 'error:' + response.error_code" in source
    assert "answered: answered ? '1' : '0'" in source


@pytest.mark.parametrize(
    "changes",
    [
        {"rate_rps": 0},
        {"rate_rps": 501},
        {"rate_rps": 100.0},
        {"duration_seconds": 4},
        {"duration_seconds": 121},
        {"warmup_seconds": 30},
        {"pre_allocated_vus": 0},
        {"max_vus": 5},
        {"operation": "1 echo"},
        {"method": "PUT"},
        {"url": "http://example.com/v1/echo?namespace=a"},
        {"url": "http://127.0.0.1:19001/v1/slow?namespace=a"},
        {"url": "http://127.0.0.1:19001/v1/echo?namespace=a&secret=x"},
        {"faults": {"error_status": 302}},
        {"faults": {"delay_ms": 2001}},
        {"faults": {"delay_dist": "exponential"}},
        {"faults": {"delay_ms": 5, "delay_dist": "uniform"}},
        {"faults": {"seed": 2147483648}},
        {"faults": {"watch_headers": ["X Tenant"]}},
        {"faults": {"watch_headers": ["X-Tenant", "x-tenant"]}},
        {"faults": {"close_every": -1}},
        {"faults": {"unknown": 1}},
    ],
)
def test_load_spec_rejects_unsafe_or_unsupported_configuration(changes):
    with pytest.raises(ValueError):
        spec(**changes)


def test_close_fault_requires_a_post_request():
    faults = HttpFaults(close_every=10)
    with pytest.raises(ValueError, match="LOAD_CONFIGURATION_INVALID"):
        spec(faults=faults)
    assert spec(method="POST", faults=faults).faults is faults


def test_summary_must_be_the_engine_counts_of_a_clean_exit():
    valid = json.dumps(summary(3, failed=1))
    assert validate_load_summary(valid, 0) == summary(3, failed=1)
    for broken in (
        summary(3, failed=1.0),
        summary(3, failed=-1),
        summary(3) | {"statuses": {}},
        summary(3) | {"failed": None},
        summary(3, failed=1) | {"engine": "locust"},
    ):
        assert validate_load_summary(json.dumps(broken), 0) is None
    assert validate_load_summary(valid, 99) is None


def test_samples_become_per_second_schema_v2_batches(tmp_path):
    content = lines(
        *flow(0, value=250),
        point("pts_http_start", 1, 1),
        point("dropped_iterations", 1, 2, offset_ms=900),
        point("pts_http_complete", 1, 900, {"outcome": "failed"}, 150),
        point("pts_http_result", 1, 1, {"result": "status:500"}, 150),
        *flow(2, "timeout", 12_000_000),
        point("http_req_duration", 2, 1.5, offset_ms=150),
    )
    run = collect(tmp_path, content, summary(3, failed=2, dropped=2))

    assert run.incomplete is False
    assert run.results == {"status:200": 1, "status:500": 1, "error:1050": 1}
    assert [batch.watermark for batch in run.batches] == [
        T0,
        T0 + timedelta(seconds=1),
        T0 + timedelta(seconds=2),
    ]
    assert {point.histogram_schema for batch in run.batches for point in batch.points} == {2}
    metrics = run.metrics
    assert (metrics.scheduled, metrics.sent, metrics.dropped) == (5, 3, 2)
    assert (metrics.completed, metrics.success, metrics.failed, metrics.timeout) == (3, 1, 2, 1)
    assert (metrics.duration_sum_us, run.durations) == (
        250 + 900 + 12_000_000,
        (250, 900, 12_000_000),
    )


@pytest.mark.parametrize(
    ("content", "engine_summary"),
    [
        ("", summary(1)),
        ("{bad json\n", summary(1)),
        (lines(point("pts_http_complete", 0, 1, {"outcome": "success"})), summary(1)),
        (
            lines(*flow(0), point("pts_http_start", 1, 1)),
            summary(2),
        ),
        (lines(*flow(0, value=1.5)), summary(1)),
        (
            lines(
                point("pts_http_start", 0, 1),
                point("pts_http_complete", 0, 1, {"outcome": "success"}),
            ),
            summary(1),
        ),
        (
            lines(flow(0)[:2], point("pts_http_result", 0, 1, {"result": "status:999"})),
            summary(1),
        ),
        (lines(*flow(0), point("pts_http_result", 0, 1, {"result": "status:200"})), summary(1)),
    ],
    ids=[
        "missing",
        "corrupt",
        "summary-missing",
        "count-mismatch",
        "non-integer-duration",
        "result-missing",
        "result-key-unknown",
        "result-duplicated",
    ],
)
def test_untrusted_samples_or_summary_disagreement_mark_the_run_incomplete(
    tmp_path, content, engine_summary
):
    run = collect(tmp_path, content, engine_summary)
    assert run.incomplete is True
    assert judge_load(spec(), run, None).verdict is INCONCLUSIVE


def test_long_runs_flush_every_second_and_never_fill_the_window_buffer(tmp_path):
    content = lines(*(item for second in range(200) for item in flow(second)))
    run = collect(tmp_path, content, summary(200))
    assert run.incomplete is False
    assert len(run.batches) == 200
    assert run.metrics.completed == 200


def recorded(seconds, rate, status="success"):
    """Batches for `seconds` full seconds of `rate` completions per second."""
    recorder = Recorder(project_id="p", run_id="r", workload_id="w", shard_id="s", attempt=1)
    batches = []
    for second in range(seconds):
        at = T0 + timedelta(seconds=second)
        for index in range(rate):
            recorder.record_sent(at, "echo")
            recorder.record_completed(at + timedelta(milliseconds=index), "echo", status, 200)
        batches.append(recorder.flush_before(at + timedelta(seconds=1)))
    return batches


def fake_k6(tmp_path):
    """A k6 stand-in: two answered requests, and the authority it was handed."""
    from pts_platform.engines.smoke import VERSIONS

    binary = tmp_path / "fake-k6"
    binary.write_text(
        "#!/usr/bin/env python3\nimport json,os,sys\n"
        "from datetime import UTC,datetime\nfrom pathlib import Path\n"
        "if 'version' in sys.argv:\n"
        f"    print('k6 {VERSIONS['k6']}');sys.exit(0)\n"
        "assert 'json=telemetry.jsonl' in sys.argv\n"
        "now=datetime.now(UTC)\n"
        "def point(metric,value,tags):\n"
        "    return json.dumps({'type':'Point','metric':metric,\n"
        "        'data':{'time':now.isoformat(),'value':value,'tags':tags}})\n"
        "samples=[point('pts_http_start',1,{}),\n"
        "         point('pts_http_complete',250,{'outcome':'success'}),\n"
        "         point('pts_http_result',1,{'result':'status:200'}),\n"
        "         point('pts_http_start',1,{}),\n"
        "         point('pts_http_complete',300,{'outcome':'success'}),\n"
        "         point('pts_http_result',1,{'result':'status:200'})]\n"
        "Path('telemetry.jsonl').write_text('\\n'.join(samples))\n"
        "Path('authority.txt').write_text(os.environ.get('SSL_CERT_FILE','')+'|'+os.environ.get('GODEBUG',''))\n"
        "Path('result.json').write_text(json.dumps(\n"
        "    {'engine':'k6','requests':2,'failed':0,'dropped':0,'iterations':2}))\n"
    )
    binary.chmod(0o755)
    return binary


def test_run_load_records_engine_resources_and_schema_v2_batches(tmp_path):
    from pts_platform.engines.load import run_load

    binary = fake_k6(tmp_path)
    recorder = Recorder(
        project_id="p",
        run_id="r",
        workload_id="w",
        shard_id="s",
        attempt=1,
        slo_thresholds_us=(300,),
    )
    workdir = tmp_path / "work"

    result = run_load(spec(rate_rps=100, duration_seconds=10), binary, workdir, recorder)

    assert (result.status, result.error, result.exit_code) == ("COMPLETED", None, 0)
    assert result.wall_seconds > 0 and result.cpu_seconds >= 0 and result.max_rss_bytes > 0
    assert result.run.results == {"status:200": 2}
    assert (result.run.metrics.completed, result.run.metrics.slo_counts) == (2, (2,))
    assert (workdir / "script.js").stat().st_mode & 0o777 == 0o600
    with pytest.raises(ValueError, match="ENGINE_BINARY_UNAVAILABLE"):
        run_load(spec(), tmp_path / "missing-k6", tmp_path / "other", recorder)
    assert not (tmp_path / "other").exists()


def test_steady_window_skips_warmup_and_the_last_partial_second():
    window = steady_window(recorded(30, 100), warmup_seconds=5)
    assert (window.seconds, window.sent, window.rps) == (24, 2400, 100.0)
    short = steady_window(recorded(8, 100), warmup_seconds=5)
    assert (short.seconds, short.sent, short.rps) == (2, 200, 100.0)
    assert steady_window(recorded(1, 100), warmup_seconds=5).seconds == 0


def clean_run(tmp_path, seconds=30):
    content = lines(*(item for second in range(seconds) for item in flow(second)))
    return collect(tmp_path, content, summary(seconds))


def test_judge_passes_only_without_drops_and_within_five_percent(tmp_path):
    passing = clean_run(tmp_path)
    verdict = judge_load(spec(rate_rps=1), passing, truth({"200": 30}))
    assert (verdict.verdict, verdict.steady_rps, verdict.deviation) == (PASS, 1.0, 0.0)

    slow = collect(
        tmp_path,
        lines(*(item for second in range(0, 60, 2) for item in flow(second))),
        summary(30),
    )
    off_target = judge_load(spec(rate_rps=1), slow, truth({"200": 30}))
    assert (off_target.verdict, round(off_target.deviation, 2)) == (FAIL, 0.51)

    dropped = collect(
        tmp_path,
        lines(
            point("dropped_iterations", 3, 1),
            *(item for second in range(30) for item in flow(second)),
        ),
        summary(30, dropped=1),
    )
    assert judge_load(spec(rate_rps=1), dropped, truth({"200": 30})).verdict is FAIL


def test_judge_is_inconclusive_without_trustworthy_truth(tmp_path):
    run = clean_run(tmp_path)
    assert judge_load(spec(rate_rps=1), run, None).verdict is INCONCLUSIVE
    assert (
        judge_load(spec(rate_rps=1), run, truth({"200": 30}, received=31)).verdict is INCONCLUSIVE
    )
    completed = truth({"200": 30}) | {"completed": 29}
    assert judge_load(spec(rate_rps=1), run, completed).verdict is INCONCLUSIVE
    assert (
        judge_load(spec(rate_rps=1), clean_run(tmp_path, 12), truth({"200": 12})).verdict
        is INCONCLUSIVE
    )


def fault_run(tmp_path, outcomes, delay_us=300):
    """A run whose requests ended as `outcomes` says, one request per second."""
    content = lines(
        *(
            item
            for second, outcome in enumerate(outcomes)
            for item in flow(second, outcome, delay_us if outcome == "success" else 1000)
        )
    )
    failed = outcomes.count("failed") + sum(outcomes.count(kind) for kind in UNANSWERED)
    results = {}
    for outcome in outcomes:
        results[RESULTS[outcome]] = results.get(RESULTS[outcome], 0) + 1
    return collect(tmp_path, content, summary(len(outcomes), failed=failed))


def test_judge_requires_every_injected_fault_to_be_observed_once(tmp_path):
    outcomes = ["success"] * 24 + ["failed"] * 3 + ["timeout"] * 3
    run = fault_run(tmp_path, outcomes)
    statuses = {"200": 24, "500": 3}
    faults = {"error": 3, "timeout": 3}
    # Every eighth request and every tenth request are disjoint for the first 30.
    configured = spec(rate_rps=1, faults=HttpFaults(error_every=8, timeout_every=10))
    assert judge_load(spec(rate_rps=1), run, truth(statuses, faults)).verdict is FAIL
    verdict = judge_load(configured, run, truth(statuses, faults))
    assert verdict.verdict is PASS

    # The client saw three of the Mock's four timeouts, or lost one of its 500 answers;
    # the request totals still agree, so only the fault counts can be wrong.
    assert (
        judge_load(configured, run, truth({"200": 23, "500": 3}, {"error": 3, "timeout": 4})).reason
        == "FAULT_COUNT_MISMATCH"
    )
    assert (
        judge_load(configured, run, truth({"200": 24, "503": 3}, faults)).reason
        == "FAULT_COUNT_MISMATCH"
    )
    # Client failures the Mock never injected are not a fault-count mismatch: the two
    # sides disagree on the request totals, so nothing can be trusted.
    assert (
        judge_load(configured, run, truth(statuses, faults) | {"failed": 4}).reason
        == "MOCK_COUNT_MISMATCH"
    )


def test_judge_counts_closed_connections_as_failures_without_an_answer(tmp_path):
    # A closed connection is any non-timeout client error; the Mock answered 24 requests.
    closed = fault_run(tmp_path, ["success"] * 24 + ["timeout"] * 3 + ["closed"] * 3)
    configured = spec(rate_rps=1, method="POST", faults=HttpFaults(close_every=10, timeout_every=8))
    verdict = judge_load(configured, closed, truth({"200": 24}, {"timeout": 3, "closed": 3}))
    assert verdict.verdict is PASS
    assert (
        judge_load(configured, closed, truth({"200": 25}, {"timeout": 3, "closed": 2})).reason
        == "FAULT_COUNT_MISMATCH"
    )


def test_judge_fails_when_the_configured_delay_is_missing_from_the_durations(tmp_path):
    # One request per second, each answered in 300 microseconds.
    run = clean_run(tmp_path)
    delayed = spec(rate_rps=1, faults=HttpFaults(delay_ms=1))
    assert judge_load(delayed, run, truth({"200": 30})).reason == "DELAY_NOT_OBSERVED"
    assert judge_load(spec(rate_rps=1), run, truth({"200": 30})).verdict is PASS
    slower = collect(
        tmp_path,
        lines(*(item for second in range(30) for item in flow(second, value=1500))),
        summary(30),
    )
    assert judge_load(delayed, slower, truth({"200": 30})).verdict is PASS


def delayed_run(tmp_path, low_us, high_us, tagged=30):
    """Thirty answered requests, one per second: even ones took `low_us`, odd ones `high_us`.

    Only the first `tagged` completion points carry the tag that marks an answered request.
    """
    points = []
    for second in range(30):
        value = low_us if second % 2 == 0 else high_us
        items = list(flow(second, "success", value))
        if second >= tagged:
            items[1] = point(
                "pts_http_complete", second, value, {"outcome": "success"}, offset_ms=150
            )
        points.extend(items)
    return collect(tmp_path, lines(*points), summary(30))


def test_distributed_delay_is_judged_against_the_mock_histogram(tmp_path):
    delayed = spec(rate_rps=1, faults=HttpFaults(delay_ms=200, delay_dist="exponential", seed=7))
    # The Mock delayed fifteen answers by 100 ms and fifteen by 300 ms.
    histogram = [0] * 301
    histogram[100], histogram[300] = 15, 15
    delays = truth({"200": 30}, delays=histogram)
    # Every client latency is its delay plus half a millisecond of overhead.
    passing = delayed_run(tmp_path, 100_500, 300_500)
    verdict = judge_load(delayed, passing, delays)
    assert (verdict.verdict, verdict.reason, len(passing.answered)) == (PASS, None, 30)
    assert verdict.delay.report() == {
        "count": 30,
        "applied_mean_ms": 200.0,
        "client_mean_ms": 200.5,
        "percentiles": [(50, 100, 100.5), (90, 300, 300.5), (99, 300, 300.5)],
        "ok": True,
    }
    # A latency below the applied delay, or an overhead out of proportion to it, means the
    # client did not observe the configured delay.
    below = delayed_run(tmp_path, 99_500, 300_500)
    assert judge_load(delayed, below, delays).reason == "DELAY_NOT_OBSERVED"
    inflated = delayed_run(tmp_path, 160_500, 360_500)
    assert judge_load(delayed, inflated, delays).reason == "DELAY_NOT_OBSERVED"
    # The histogram must count exactly the requests the client saw answered: a completion
    # point without the answer tag, or a histogram bin short of the total, disagrees.
    untagged = delayed_run(tmp_path, 100_500, 300_500, tagged=29)
    mismatch = judge_load(delayed, untagged, delays)
    assert (mismatch.verdict, mismatch.reason) == (INCONCLUSIVE, "MOCK_COUNT_MISMATCH")
    short = list(histogram)
    short[100] = 14
    mismatch = judge_load(delayed, passing, truth({"200": 30}, delays=short))
    assert (mismatch.verdict, mismatch.reason) == (INCONCLUSIVE, "MOCK_COUNT_MISMATCH")
    # Only answered requests are compared: the timeouts and closed connections of a combined
    # configuration have no applied delay.
    combined = fault_run(tmp_path, ["success"] * 24 + ["failed"] * 3 + ["timeout"] * 3)
    assert len(combined.answered) == 27


def stairs(**changes):
    return spec(
        **(
            dict(
                profile="stages",
                stages=((100, 10), (300, 10), (500, 10)),
                rate_rps=500,
                pre_allocated_vus=50,
            )
            | changes
        )
    )


def spikes(**changes):
    return spec(
        **(
            dict(
                profile="spike",
                rate_rps=500,
                baseline_rps=50,
                spike_rps=500,
                spike_seconds=3,
                interval_seconds=10,
                spikes=4,
                pre_allocated_vus=50,
            )
            | changes
        )
    )


def test_profiles_shape_the_duration_the_levels_and_the_windows():
    # Three levels climb 1 s and hold 10 s each; a window opens 2 s after a level is reached.
    assert stairs().duration_seconds == 33
    assert stairs().levels == ((100, 1), (100, 10), (300, 1), (300, 10), (500, 1), (500, 10))
    assert stairs().profile_windows == (
        ("stage-1", 3, 11, 100),
        ("stage-2", 14, 22, 300),
        ("stage-3", 25, 33, 500),
    )
    # Four spikes of 3 s every 10 s over a baseline held 5 s between them.
    assert spikes().duration_seconds == 40 and spikes().baseline_hold == 5
    assert spikes().levels[:4] == ((500, 1), (500, 3), (50, 1), (50, 5))
    assert spikes().profile_windows[:2] == (("spike-1", 2, 4, 500), ("baseline-1", 7, 10, 50))
    assert len(spikes().profile_windows) == 8


def test_profiles_are_compiled_to_a_ramping_arrival_rate():
    source = compile_load(stairs()).source
    assert "executor:'ramping-arrival-rate', startRate:100, timeUnit:'1s'" in source
    levels = [(100, 1), (100, 10), (300, 1), (300, 10), (500, 1), (500, 10)]
    assert (
        "stages:["
        + ", ".join(f"{{target:{rate}, duration:'{seconds}s'}}" for rate, seconds in levels)
        + "]"
        in source
    )
    assert "executor:'constant-arrival-rate'" not in source
    assert (
        "startRate:50, timeUnit:'1s', stages:[{target:500, duration:'1s'}"
        in compile_load(spikes()).source
    )


def test_profiles_reject_shapes_the_quota_or_the_engine_cannot_hold():
    # Each shape is built inside the check, so an invalid one raises there and only there.
    for broken in (
        lambda: stairs(stages=((300, 10), (100, 10)), rate_rps=100),
        lambda: stairs(stages=((100, 10), (300, 10), (500, 10)), rate_rps=300),
        lambda: stairs(stages=((100, 10), (300, 5))),
        lambda: stairs(stages=((100, 10), (300, 600), (500, 10)), rate_rps=500),
        lambda: spec(stages=((100, 10), (300, 10))),
        lambda: spikes(baseline_rps=500),
        lambda: spikes(spike_seconds=2),
        lambda: spikes(interval_seconds=9),
        lambda: spikes(spikes=1),
        lambda: spikes(stages=((100, 10), (500, 10))),
        lambda: stairs(baseline_rps=10),
        lambda: spec(profile=[]),
        lambda: spikes(spikes="4"),
        lambda: spec(faults=HttpFaults(biz_error_every=2)),
        lambda: spec(faults=HttpFaults(auth_mode="jwt")),
        lambda: spec(faults=HttpFaults(watch_headers=["X-Trace"])),
        lambda: HttpFaults(auth_fault_every=2),
    ):
        with pytest.raises(ValueError):
            broken()


def profile_run(tmp_path, configured, scale=None):
    """A run whose requests start at each level's rate over the whole profile.

    `scale` maps a level's rate to the fraction of it actually sent.
    """
    scale = scale or {}
    points = []
    base = 0.0
    total = 0
    for rate, seconds in configured.levels:
        sent = int(rate * scale.get(rate, 1.0))
        total += sent * seconds
        for second in range(seconds):
            for index in range(sent):
                at = base + second + index / sent
                done = {"outcome": "success", "answered": "1"}
                points += (
                    point("pts_http_start", at, 1),
                    point("pts_http_complete", at + 0.005, 300, done),
                    point("pts_http_result", at + 0.005, 1, {"result": "status:200"}),
                )
        base += seconds
    return collect(tmp_path, lines(*points), summary(total))


def test_profile_levels_are_judged_window_by_window(tmp_path):
    counted = lambda run: truth({"200": run.metrics.sent})  # noqa: E731
    run = profile_run(tmp_path, stairs())
    verdict = judge_load(stairs(), run, counted(run))
    assert (verdict.verdict, verdict.reason) == (PASS, None)
    assert [entry["measured_rps"] for entry in verdict.profile] == [100.0, 300.0, 500.0]
    # A level held at 80 % of its rate fails the gate, and only its own window is off.
    run = profile_run(tmp_path, stairs(), scale={300: 0.8})
    verdict = judge_load(stairs(), run, counted(run))
    assert (verdict.verdict, verdict.reason) == (FAIL, "PROFILE_DEVIATION")
    assert [round(entry["deviation"], 2) for entry in verdict.profile] == [0.0, 0.2, 0.0]
    # Spikes and the baseline between them are each judged in their own windows.
    run = profile_run(tmp_path, spikes())
    verdict = judge_load(spikes(), run, counted(run))
    assert (verdict.verdict, verdict.reason) == (PASS, None)
    assert [entry["measured_rps"] for entry in verdict.profile] == [500.0, 50.0] * 4
    # A spike that stays at the baseline, or a baseline that disappears, fails the gate.
    for scale in ({500: 0.1}, {50: 0.0}):
        run = profile_run(tmp_path, spikes(), scale=scale)
        assert judge_load(spikes(), run, counted(run)).reason == "PROFILE_DEVIATION"


def test_a_run_over_tls_is_given_the_mock_authority_and_nothing_else(tmp_path):
    from pts_platform.engines.load import run_load

    # A genuine CA from httpx's pinned trust bundle, without relying on OS configuration.
    cert = ssl.create_default_context(cafile=certifi.where()).get_ca_certs(binary_form=True)[0]
    authority_pem = ssl.DER_cert_to_PEM_cert(cert)
    secure = URL.replace("http://", "https://")
    assert spec(url=secure).tls and not spec().tls
    recorder = Recorder(project_id="p", run_id="r", workload_id="w", shard_id="s", attempt=1)
    binary = fake_k6(tmp_path)
    # Over TLS the authority is required; in plaintext one must not be handed over.
    with pytest.raises(ValueError, match="TLS_AUTHORITY_REQUIRED"):
        run_load(spec(url=secure), binary, tmp_path / "required", recorder)
    assert not (tmp_path / "required" / "script.js").exists()
    with pytest.raises(ValueError, match="TLS_AUTHORITY_UNEXPECTED"):
        run_load(spec(), binary, tmp_path / "unexpected", recorder, ca_pem=authority_pem)
    for invalid in (
        "not PEM",
        "-----BEGIN CERTIFICATE-----\nQUJD\n-----END CERTIFICATE-----\n",
        authority_pem * 2,
        b"not text",
    ):
        with pytest.raises(ValueError, match="TLS_AUTHORITY_INVALID"):
            run_load(spec(url=secure), binary, tmp_path / "invalid", recorder, ca_pem=invalid)
        assert not (tmp_path / "invalid").exists()
    result = run_load(spec(url=secure), binary, tmp_path / "secure", recorder, ca_pem=authority_pem)
    assert (result.status, result.error) == ("COMPLETED", None)
    authority = tmp_path / "secure" / "ca.pem"
    assert authority.read_text() == authority_pem
    assert authority.stat().st_mode & 0o777 == 0o600
    # The engine learns the authority through its environment alone, and nothing of it
    # reaches a plaintext run.
    assert (tmp_path / "secure" / "authority.txt").read_text() == (
        "ca.pem|x509sslcertoverrideplatform=1"
    )
    plain = Recorder(project_id="p", run_id="r", workload_id="w", shard_id="s", attempt=1)
    run_load(spec(), binary, tmp_path / "plain", plain)
    assert (tmp_path / "plain" / "authority.txt").read_text() == "|"
    assert not (tmp_path / "plain" / "ca.pem").exists()


def test_judge_needs_the_mock_to_confirm_how_the_run_arrived(tmp_path):
    run = clean_run(tmp_path)
    secure = spec(rate_rps=1, url=URL.replace("http://", "https://"))
    over_tls = {"handshakes": 3, "requests": {"1.3": 32}, "business_requests": 30}
    assert judge_load(secure, run, truth({"200": 30}, tls=over_tls)).verdict is PASS
    # Handshakes the Mock did not complete, or a request outside TLS 1.2 and 1.3, leave
    # it unconfirmed that the run used TLS; so does a Mock that saw TLS on a plaintext run.
    for seen in (
        {},
        "unexpected",
        {"handshakes": 3, "requests": {"1.3": 32}},
        over_tls | {"business_requests": 29},
        over_tls | {"handshakes": True},
        over_tls | {"handshakes": -1},
        over_tls | {"requests": {"1.3": 29}},
        over_tls | {"requests": {"1.3": 33, "1.2": -1}},
        over_tls | {"requests": ["1.3"]},
        {"handshakes": 0, "requests": {"1.3": 30}},
        {"handshakes": 3, "requests": {}},
        {"handshakes": 3, "requests": {"1.1": 30}},
        {"handshakes": 3, "requests": {"1.3": 29, "1.1": 1}},
    ):
        assert judge_load(secure, run, truth({"200": 30}, tls=seen)).reason == (
            "TLS_TRUTH_MISMATCH"
        )
    assert judge_load(spec(rate_rps=1), run, truth({"200": 30})).verdict is PASS
    assert judge_load(spec(rate_rps=1), run, truth({"200": 30}, tls=over_tls)).reason == (
        "TLS_TRUTH_MISMATCH"
    )


def test_partial_results_cannot_pass_after_reaggregation(tmp_path):
    from pts_platform.metrics import aggregate

    for damaged, engine in [
        (lines(*flow(0)) + "{truncated", summary(1)),
        (lines(*flow(0), point("pts_http_start", 1, 1)), summary(1, iterations=2)),
        (lines(*flow(0, value=2**65)), summary(1)),
        (lines(*flow(0)) + "[" * 2000 + "]" * 2000, summary(1)),
        (lines(*flow(0)) + " " * 70000 + lines(point("ignored", 1, 0)), summary(1)),
    ]:
        run = collect(tmp_path, damaged, engine)
        assert run.incomplete and run.metrics.incomplete
        assert aggregate(run.batches).judge(0.5, 500) == INCONCLUSIVE


def test_steady_rate_sums_producers_once_even_when_they_share_a_second():
    producers = []
    for shard in ("a", "b"):
        recorder = Recorder(project_id="p", run_id="r", workload_id="w", shard_id=shard, attempt=1)
        for second in range(4):
            recorder.record_sent(T0 + timedelta(seconds=second), "echo")
        producers.append(recorder.flush_before(T0 + timedelta(seconds=4)))
    measured = steady_window([*producers, producers[0]], warmup_seconds=0)
    assert (measured.seconds, measured.sent, measured.rps) == (3, 6, 2.0)


def test_all_sample_limits_apply_before_expanding_counts(tmp_path, monkeypatch):
    from pts_platform.engines import samples

    content = lines(*flow(0))
    with monkeypatch.context() as patch:
        patch.setattr(samples, "MAX_SAMPLE_BYTES", len(content.encode()) - 1)
        assert collect(tmp_path, content, summary(1)).incomplete
    with monkeypatch.context() as patch:
        patch.setattr(samples, "MAX_SAMPLE_POINTS", 2)
        assert collect(tmp_path, content, summary(1)).incomplete
    huge = content + lines(point("dropped_iterations", 1, 1_000_000_000))
    assert collect(tmp_path, huge, summary(1, dropped=1_000_000_000)).incomplete
    sample = point("pts_http_start", 0, 1)
    sample["data"]["time"] = "0001-01-01T00:00:00+10:00"
    assert collect(tmp_path, content + lines(sample), summary(1)).incomplete
    assert collect(tmp_path, content + lines(*flow(5000)), summary(2)).incomplete


@pytest.mark.parametrize(
    "bad",
    [
        {"statuses": None},
        {"statuses": {"200": 30.0}},
        {"faults": {"timeout": 0}},
        {"faults": None},
        {"received": float("inf")},
        {"failed": False},
    ],
)
def test_malformed_counts_are_not_a_pass(tmp_path, bad):
    verdict = judge_load(spec(rate_rps=1), clean_run(tmp_path), truth({"200": 30}) | bad)
    assert (verdict.verdict, verdict.reason) == (INCONCLUSIVE, "MOCK_COUNT_MISMATCH")


def test_distributed_delay_without_any_answers_is_inconclusive(tmp_path):
    run = fault_run(tmp_path, ["timeout"] * 30)
    configured = spec(
        rate_rps=1, faults=HttpFaults(delay_dist="exponential", delay_ms=100, timeout_every=1)
    )
    empty = truth({}, {"timeout": 30}, delays=[0, 0])
    assert judge_load(configured, run, empty).verdict == INCONCLUSIVE


def test_configured_sequence_fault_cannot_disappear_from_both_sides(tmp_path):
    configured = spec(rate_rps=1, faults=HttpFaults(timeout_every=3))
    result = judge_load(configured, clean_run(tmp_path), truth({"200": 30}))
    assert (result.verdict, result.reason) == (FAIL, "FAULT_COUNT_MISMATCH")


def test_overlapping_faults_follow_the_mock_precedence(tmp_path):
    configured = spec(
        rate_rps=1,
        method="POST",
        faults=HttpFaults(close_every=4, timeout_every=3, error_every=2),
    )
    outcomes = []
    for number in range(1, 31):
        if number % 4 == 0:
            outcomes.append("closed")
        elif number % 3 == 0:
            outcomes.append("timeout")
        elif number % 2 == 0:
            outcomes.append("failed")
        else:
            outcomes.append("success")
    observed = truth({"200": 10, "500": 5}, {"closed": 7, "timeout": 8, "error": 5})
    run = fault_run(tmp_path, outcomes)
    assert judge_load(configured, run, observed).verdict == PASS
    assert judge_load(spec(rate_rps=1), run, observed).reason == "FAULT_COUNT_MISMATCH"
