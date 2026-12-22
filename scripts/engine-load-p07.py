"""Run the P07 local gate: fixed-rate k6 load and fault runs against a fresh loopback Go Mock."""

import json
import platform
import sys
import uuid
from urllib.request import Request

from engine_gate import HOST, K6, K6_TLS, ROOT, mock_counts, mock_session, tls_engine_note
from pts_platform.engines.chain import STEPS, ChainSpec, judge_chain, run_chain
from pts_platform.engines.load import HttpFaults, LoadSpec, judge_load, run_load
from pts_platform.metrics import Recorder

SLO_THRESHOLDS_US = (1000, 5000)
# V1.2 8.2: the v2 bounds are rounded up to whole microseconds, so a bucket may be up to
# one microsecond wider than 5 % of its lower bound.
WIDTH_TOLERANCE_US = 1
# (group, name, RPS, seconds, method, pre-allocated VUs, faults). Every fault run changes
# one thing at 50 RPS. VUs that a run keeps busy are allocated up front, so starting the
# engine never costs a dropped iteration: a held request occupies a VU for its whole wait.
CONFIGS = (
    ("fixed", "fixed-100", 100, 30, "GET", 10, HttpFaults()),
    ("fixed", "fixed-500", 500, 30, "GET", 50, HttpFaults()),
    ("fault", "error", 50, 20, "GET", 10, HttpFaults(error_every=4)),
    ("fault", "rate-limit", 50, 20, "GET", 10, HttpFaults(limit_per_second=35)),
    ("fault", "timeout", 50, 20, "GET", 40, HttpFaults(timeout_every=10)),
    # A POST is required: Go's transport repeats a GET whose reused connection was closed.
    ("fault", "close", 50, 20, "POST", 10, HttpFaults(close_every=10)),
    ("delay", "delay-200", 100, 20, "GET", 40, HttpFaults(delay_ms=200)),
    # An exponential delay with mean 200 ms spreads the raw latencies from 0 to 2 s: half of
    # them lie below 139 ms and one percent above 921 ms.
    (
        "delay",
        "delay-exp-200",
        100,
        20,
        "GET",
        40,
        HttpFaults(delay_ms=200, delay_dist="exponential", seed=7),
    ),
    # Stairs: 100, 300 and 500 RPS, each reached over 1 s and held for 10 s. The rate is
    # the peak; an optional eighth element carries the rest of the LoadSpec.
    (
        "stages",
        "stages-100-300-500",
        500,
        33,
        "GET",
        50,
        HttpFaults(),
        dict(profile="stages", stages=((100, 10), (300, 10), (500, 10))),
    ),
    # Spikes: 500 RPS for 3 s every 10 s over a baseline of 50 RPS, four times.
    (
        "spike",
        "spike-50-500",
        500,
        40,
        "GET",
        50,
        HttpFaults(),
        dict(
            profile="spike",
            baseline_rps=50,
            spike_rps=500,
            spike_seconds=3,
            interval_seconds=10,
            spikes=4,
        ),
    ),
)
# Faults the Mock must inject on a fixed sequence number, so their counts follow from
# the received total alone; the rate limit depends on time and the delay on no count.
SEQUENCED = {"error": ("error", 4), "timeout": ("timeout", 10), "close": ("closed", 10)}
# The order chain, login then order, query and cancel, is one transaction per iteration;
# every fourth order of the second run fails with a business code in an HTTP 200.
CHAIN_CONFIGS = (
    ("chain", "order-chain", dict(rate_chains_per_s=50, duration_seconds=20), HttpFaults()),
    (
        "chain",
        "order-chain-biz-error",
        dict(rate_chains_per_s=50, duration_seconds=20),
        HttpFaults(biz_error_every=4),
    ),
    # The same fault rate with the two other auth modes: every fourth login receives a
    # credential the Mock refuses, an expired JWT or a revoked API key, so the chain stops.
    (
        "chain",
        "order-chain-jwt",
        dict(rate_chains_per_s=50, duration_seconds=20),
        HttpFaults(auth_mode="jwt", auth_fault_every=4),
    ),
    (
        "chain",
        "order-chain-apikey",
        dict(rate_chains_per_s=50, duration_seconds=20),
        HttpFaults(auth_mode="apikey", auth_fault_every=4),
    ),
    # Two common headers reach every step; the query drops one of them and the cancel
    # overrides it. The Mock counts, per step, the requests that carried each header.
    (
        "chain",
        "order-chain-headers",
        dict(
            rate_chains_per_s=50,
            duration_seconds=20,
            headers={"X-Tenant": "demo", "X-Trace": "chain"},
            step_headers={"query": {"x-trace": None}, "cancel": {"X-TRACE": "cancel"}},
        ),
        HttpFaults(watch_headers=("X-Tenant", "X-Trace")),
    ),
    # A seeded 25 % chance that an order fails with a business code: the funnel of the
    # chain is a binomial sample, and the configured rate must lie in its confidence range.
    (
        "chain",
        "order-chain-funnel",
        dict(rate_chains_per_s=50, duration_seconds=20),
        HttpFaults(biz_error_rate_bp=2500, seed=7),
    ),
)
# The same runs over https, against a Mock started with -tls: k6 verifies the Mock's
# throwaway certificate against the authority it announced, and the Mock counts the
# handshakes and the negotiated versions.
TLS_CONFIGS = (("https", "https-100", 100, 20, "GET", 10, HttpFaults()),)
TLS_CHAIN_CONFIGS = (
    ("https", "order-chain-https", dict(rate_chains_per_s=50, duration_seconds=20), HttpFaults()),
)
# A comma-separated argument selects groups, so one part of the gate can be repeated alone.
if len(sys.argv) > 1:
    groups = set(sys.argv[1].split(","))
    known = {group for group, *_ in (*CONFIGS, *CHAIN_CONFIGS, *TLS_CONFIGS, *TLS_CHAIN_CONFIGS)}
    unknown = groups - known
    if unknown:
        raise SystemExit("UNKNOWN_GROUP " + ",".join(sorted(unknown)))
    CONFIGS = tuple(config for config in CONFIGS if config[0] in groups)
    CHAIN_CONFIGS = tuple(config for config in CHAIN_CONFIGS if config[0] in groups)
    TLS_CONFIGS = tuple(config for config in TLS_CONFIGS if config[0] in groups)
    TLS_CHAIN_CONFIGS = tuple(config for config in TLS_CHAIN_CONFIGS if config[0] in groups)

run_root = ROOT / ".local/poc" / ("load-p07-" + uuid.uuid4().hex)
TLS_ENGINE_NOTE = tls_engine_note() if TLS_CONFIGS or TLS_CHAIN_CONFIGS else None
run_root.mkdir(parents=True, mode=0o700)
records = []


def run_echo(config, origin, opener, ca_pem):
    group, name, rate, seconds, method, pre_allocated_vus, faults, *extra = config
    engine = K6_TLS if ca_pem else K6
    namespace = "load-" + uuid.uuid4().hex[:12]
    request = Request(
        origin + "/__admin/config?namespace=" + namespace,
        data=json.dumps(faults.model_dump()).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with opener.open(request, timeout=2) as response:
        if response.status != 200:
            raise RuntimeError("MOCK_CONFIG_REJECTED")
    spec = LoadSpec(
        url=f"{origin}/v1/echo?namespace={namespace}",
        rate_rps=rate,
        duration_seconds=seconds,
        method=method,
        pre_allocated_vus=pre_allocated_vus,
        faults=faults,
        **(extra[0] if extra else {}),
    )
    recorder = Recorder(
        project_id="p",
        run_id="p07-local",
        workload_id=name,
        shard_id="s",
        attempt=1,
        slo_thresholds_us=SLO_THRESHOLDS_US,
    )
    result = run_load(spec, engine, run_root / f"k6-{name}", recorder, ca_pem=ca_pem)
    if result.run is None:
        raise RuntimeError(f"LOAD_ENGINE_FAILED {name}: {result.status} {result.error}")
    truth = mock_counts(opener, origin, namespace)
    verdict = judge_load(spec, result.run, truth)
    metrics = result.run.metrics
    durations = sorted(result.run.durations)
    quantiles = []
    for percentile in (50, 95, 99):
        raw = durations[-(-percentile * len(durations) // 100) - 1] if durations else None
        lower, upper = metrics.quantile(percentile / 100) or (None, None)
        # The first bucket starts at zero: its width is the schema's finest resolution,
        # so the relative bound applies only from the second bucket on.
        width_ok = upper is not None and (
            lower == 0 or (upper - lower) <= 0.05 * lower + WIDTH_TOLERANCE_US
        )
        quantiles.append(
            {
                "percentile": percentile,
                "raw_nearest_rank_us": raw,
                "interval_us": [lower, upper],
                "relative_width": round((upper - lower) / lower, 6)
                if upper is not None and lower
                else None,
                "covers_raw": (
                    raw is not None
                    and upper is not None
                    and (lower < raw <= upper or raw == lower == 0)
                ),
                "width_within_bound": width_ok,
            }
        )
    slo_truth = [sum(duration <= limit for duration in durations) for limit in SLO_THRESHOLDS_US]
    sequenced = SEQUENCED.get(name)
    as_configured = (
        None
        if sequenced is None
        else truth["faults"][sequenced[0]] == truth["received"] // sequenced[1]
    )
    record = {
        "group": group,
        "tls": spec.tls,
        "config": name,
        "method": method,
        "rate_rps": rate,
        "duration_seconds": seconds,
        "pre_allocated_vus": pre_allocated_vus,
        "faults": faults.model_dump(),
        "engine_status": result.status,
        "engine_exit_code": result.exit_code,
        "wall_seconds": round(result.wall_seconds, 3),
        "engine_cpu_seconds": round(result.cpu_seconds, 3),
        "engine_max_rss_bytes": result.max_rss_bytes,
        "verdict": verdict.verdict,
        "reason": verdict.reason,
        "steady_rps": round(verdict.steady_rps, 4),
        "deviation": round(verdict.deviation, 6),
        "scheduled": metrics.scheduled,
        "sent": metrics.sent,
        "completed": metrics.completed,
        "success": metrics.success,
        "failed": metrics.failed,
        "timeout": metrics.timeout,
        "dropped": metrics.dropped,
        "results": result.run.results,
        "mock_truth": truth,
        "mock_faults_as_configured": as_configured,
        "slo_thresholds_us": list(SLO_THRESHOLDS_US),
        "slo_counts": list(metrics.slo_counts),
        "slo_counts_from_raw": slo_truth,
        "quantiles": quantiles,
        "delay": None if verdict.delay is None else verdict.delay.report(),
        "profile": verdict.profile,
        "incomplete": result.run.incomplete,
    }
    print(
        f"{name}: {verdict.verdict} {verdict.reason or ''} steady {verdict.steady_rps:.2f} RPS, "
        f"deviation {verdict.deviation:.3%}, sent {metrics.sent}, "
        f"results {result.run.results}, "
        f"mock {truth['statuses']} {truth['faults']}, dropped {metrics.dropped}, "
        + (f"tls {truth['tls']}, " if spec.tls else "")
        + f"cpu {result.cpu_seconds:.2f}s, rss {result.max_rss_bytes} B"
        + (f", {verdict.delay.summary()}" if verdict.delay else "")
        + (
            ", "
            + ", ".join(
                f"{entry['window']} {entry['measured_rps']:.1f}" for entry in verdict.profile
            )
            if verdict.profile
            else ""
        ),
        flush=True,
    )
    return record


def run_chain_config(config, origin, opener, ca_pem):
    group, name, settings, faults = config
    engine = K6_TLS if ca_pem else K6
    namespace = "chain-" + uuid.uuid4().hex[:12]
    request = Request(
        origin + "/__admin/config?namespace=" + namespace,
        data=json.dumps(faults.model_dump()).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with opener.open(request, timeout=2) as response:
        if response.status != 200:
            raise RuntimeError("MOCK_CONFIG_REJECTED")
    spec = ChainSpec(url=origin, namespace=namespace, faults=faults, **settings)
    recorder = Recorder(
        project_id="p",
        run_id="p07-local",
        workload_id=name,
        shard_id="s",
        attempt=1,
        slo_thresholds_us=SLO_THRESHOLDS_US,
    )
    transactions = Recorder(
        project_id="p",
        run_id="p07-local",
        workload_id=f"{name}-transactions",
        shard_id="s",
        attempt=1,
        slo_thresholds_us=SLO_THRESHOLDS_US,
    )
    result = run_chain(
        spec,
        engine,
        run_root / f"k6-{name}",
        recorder,
        transactions,
        ca_pem=ca_pem,
    )
    if result.run is None:
        raise RuntimeError(f"CHAIN_ENGINE_FAILED {name}: {result.status} {result.error}")
    truth = mock_counts(opener, origin, namespace)
    verdict = judge_chain(spec, result.run, truth)
    run = result.run

    def p50(values):
        ordered = sorted(values)
        return round(ordered[len(ordered) // 2] / 1000, 3) if ordered else None

    steps = {
        step: {
            "sent": stats.sent,
            "success": stats.success,
            "failed": stats.failed,
            "biz_failed": stats.biz_failed,
            "timeout": stats.timeout,
            "p50_ms": p50(stats.durations),
        }
        for step, stats in run.steps.items()
    }
    record = {
        "group": group,
        "tls": spec.tls,
        "config": name,
        **settings,
        "faults": faults.model_dump(),
        "engine_status": result.status,
        "engine_exit_code": result.exit_code,
        "wall_seconds": round(result.wall_seconds, 3),
        "engine_cpu_seconds": round(result.cpu_seconds, 3),
        "engine_max_rss_bytes": result.max_rss_bytes,
        "verdict": verdict.verdict,
        "reason": verdict.reason,
        "steady_chains_per_s": None
        if verdict.chains_per_s is None
        else round(verdict.chains_per_s, 4),
        "deviation": round(verdict.deviation, 6),
        "chains": {
            "started": run.logins,
            "success": len(run.chain_success_us),
            "failed": len(run.chain_failed_us),
            "p50_ms": p50(run.chain_success_us),
        },
        "steps": steps,
        "dropped": run.transactions.dropped,
        "transactions": {
            "sent": run.transactions.sent,
            "completed": run.transactions.completed,
            "success": run.transactions.success,
            "failed": run.transactions.failed,
        },
        "mock_truth": truth,
        "funnel": verdict.funnel,
        "incomplete": run.incomplete,
    }
    print(
        f"{name}: {verdict.verdict} {verdict.reason or ''} "
        f"steady {verdict.chains_per_s and round(verdict.chains_per_s, 2)} chains/s, "
        f"deviation {verdict.deviation:.3%}, "
        f"chains started {run.logins}, success {len(run.chain_success_us)}, "
        f"failed {len(run.chain_failed_us)}, "
        + ", ".join(
            f"{step} {steps[step]['sent']}/{steps[step]['success']}"
            f"{'' if not steps[step]['biz_failed'] else '/' + str(steps[step]['biz_failed'])}"
            for step in STEPS
        )
        + f", mock {truth['chain']}, dropped {run.transactions.dropped}, "
        f"cpu {result.cpu_seconds:.2f}s, rss {result.max_rss_bytes} B"
        + (f", headers {truth['chain'].get('headers')}" if spec.headers else "")
        + (f", tls {truth['tls']}" if spec.tls else ""),
        flush=True,
    )
    return record


for secure, echoes, chains in (
    (False, CONFIGS, CHAIN_CONFIGS),
    (True, TLS_CONFIGS, TLS_CHAIN_CONFIGS),
):
    if not echoes and not chains:
        continue
    with mock_session(run_root, "mock-http", secure=secure) as session:
        for config in echoes:
            records.append(run_echo(config, *session))
        for config in chains:
            records.append(run_chain_config(config, *session))

passed = all(
    record["verdict"] == "PASS"
    and (
        # A chain is judged by its own counts; an echo run also by its quantiles.
        "steps" in record
        or (
            record["slo_counts"] == record["slo_counts_from_raw"]
            and all(q["covers_raw"] and q["width_within_bound"] for q in record["quantiles"])
            and record["mock_faults_as_configured"] is not False
        )
    )
    for record in records
)
report = {
    "profile": f"{HOST}-local-p07",
    "platform": f"{platform.system()}-{platform.machine()}",
    "python": platform.python_version(),
    "slo_thresholds_us": list(SLO_THRESHOLDS_US),
    "records": records,
    "passed": passed,
}
if any(record["tls"] for record in records):
    report["tls_engine"] = TLS_ENGINE_NOTE
(run_root / "report.json").write_text(json.dumps(report, indent=2) + "\n")
print("REPORT=" + str(run_root / "report.json"))
if not passed:
    raise SystemExit("P07_LOCAL_GATE_FAILED")
