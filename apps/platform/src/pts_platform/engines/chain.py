"""The order chain, login then order, query and cancel, in one k6 iteration against the Mock."""

import json
import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Annotated

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    StrictStr,
    field_validator,
    model_validator,
)

from pts_platform.metrics import (
    FAIL,
    INCONCLUSIVE,
    PASS,
    Aggregate,
    MetricBatch,
    Recorder,
    aggregate,
)
from pts_platform.metrics.contract import Operation

from .compiler import CompiledScript
from .load import (
    MAX_COUNT_ERROR,
    MAX_DEVIATION,
    MIN_STEADY_SECONDS,
    HttpFaults,
)
from .models import SmokeSpec
from .process import run_process
from .samples import k6_summary, mark_loss, read_summary, samples_from
from .smoke import verify_engine
from .snapshot_metrics import METRIC_FILE
from .tls import authority_env, authority_pem, tls_truth_reason
from .truth import valid_counts

# V1.2 19.2 keeps the local quota at 500 requests per second; a chain is up to four.
MAX_RATE_CHAINS_S = 125
MAX_DURATION_SECONDS = 120
STEPS = ("login", "order", "query", "cancel")
_SAMPLE_METRICS = frozenset(
    {
        "pts_http_start",
        "pts_http_complete",
        "pts_http_result",
        "pts_chain_start",
        "pts_chain_complete",
        "dropped_iterations",
    }
)
_SUMMARY_KEYS = {"engine", "requests", "dropped", "iterations"}
# A result is the status the Mock answered with, or the k6 error code the client saw instead.
_RESULT_KEY = re.compile(r"(?:status:[1-5]\d\d|error:\d{1,4})")
_OUTCOMES = frozenset({"success", "failed", "timeout", "biz_failed"})
# A header name is an HTTP token; a value is printable ASCII without line breaks.
_HEADER_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
_HEADER_VALUE = re.compile(r"[\x20-\x7e]+")
# The engine sets these itself: the credential, the body type and the framing.
_RESERVED_HEADERS = frozenset(
    {"authorization", "content-type", "x-api-key", "host", "content-length", "__proto__"}
)
# The funnel gate uses a 99.9 % confidence interval: with about a thousand attempts the
# interval is a few points wide, and a configured rate inside it is no fluke.
FUNNEL_Z = 3.291


def wilson_interval(failures: int, trials: int, z: float = FUNNEL_Z) -> tuple[float, float]:
    """The Wilson score interval for the probability of a failure, from `failures` of `trials`."""
    if (
        type(failures) is not int
        or type(trials) is not int
        or not 0 <= failures <= trials
        or not trials
        or type(z) not in {float, int}
        or not 0 < z < math.inf
    ):
        raise ValueError("FUNNEL_SAMPLE_INVALID")
    share = failures / trials
    squared = z * z
    center = (share + squared / (2 * trials)) / (1 + squared / trials)
    half = z * math.sqrt(share * (1 - share) / trials + squared / (4 * trials * trials))
    radius = half / (1 + squared / trials)
    return (
        0.0 if not failures else center - radius,
        1.0 if failures == trials else center + radius,
    )


def conversion(steps: dict[str, "StepStats"]) -> dict[str, dict[str, float]]:
    """The funnel of the chain: for every step how many requests entered and succeeded."""
    return {
        step: {
            "entered": stats.sent,
            "success": stats.success,
            "rate": stats.success / stats.sent if stats.sent else 0.0,
        }
        for step, stats in steps.items()
    }


def _canonical(lower: str) -> str:
    """The spelling the Mock records a header name in: first letter after a hyphen upper."""
    return "-".join(part.capitalize() for part in lower.split("-"))


class ChainSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    # The Mock's origin; every step adds its own path and the namespace.
    url: Annotated[StrictStr, Field(max_length=512)]
    namespace: Annotated[StrictStr, Field(pattern=r"^[a-z0-9-]{1,64}$")]
    rate_chains_per_s: Annotated[StrictInt, Field(ge=1, le=MAX_RATE_CHAINS_S)]
    duration_seconds: Annotated[StrictInt, Field(ge=5, le=MAX_DURATION_SECONDS)]
    warmup_seconds: Annotated[StrictInt, Field(ge=0)] = 5
    pre_allocated_vus: Annotated[StrictInt, Field(ge=1, le=100)] = 10
    max_vus: Annotated[StrictInt, Field(ge=1, le=500)] = 50
    # Headers every step of the chain sends, by their original spelling.
    headers: dict[StrictStr, StrictStr] = {}
    # Per step, a header of the common set with a new value, or with None to leave it out.
    step_headers: dict[StrictStr, dict[StrictStr, StrictStr | None]] = {}
    faults: HttpFaults = HttpFaults()
    operation: Operation = "order_chain"

    @model_validator(mode="after")
    def headers_are_inheritable(self):
        # Header names are case-insensitive, so one mapping cannot hold two spellings of
        # the same name; the engine's own headers cannot be overridden or dropped.
        mappings = [self.headers, *(overrides for overrides in self.step_headers.values())]
        for mapping in mappings:
            seen = set()
            for name, value in mapping.items():
                lower = name.lower()
                if (
                    not _HEADER_NAME.fullmatch(name)
                    or lower in _RESERVED_HEADERS
                    or lower in seen
                    or (
                        value is not None
                        and (not _HEADER_VALUE.fullmatch(value) or len(value) > 512)
                    )
                ):
                    raise ValueError("CHAIN_HEADER_INVALID")
                seen.add(lower)
        if any(step not in STEPS for step in self.step_headers):
            raise ValueError("CHAIN_CONFIGURATION_INVALID")
        return self

    @property
    def tls(self) -> bool:
        """Whether the Mock is reached over TLS, which the https scheme alone decides."""
        return self.url.startswith("https://")

    @field_validator("url")
    @classmethod
    def loopback_origin_only(cls, value):
        # The smoke fixture rules decide what a loopback target is; the chain adds its paths.
        if not SmokeSpec.describes(f"{value}/v1/echo?namespace=chain"):
            raise ValueError("CHAIN_TARGET_NOT_ALLOWED")
        return value

    @property
    def effective_headers(self) -> dict[str, dict[str, str]]:
        """Resolve HTTP names once, before JavaScript's case-sensitive object operations."""
        common = {_canonical(name): value for name, value in self.headers.items()}
        resolved = {}
        for step in STEPS:
            merged = common.copy()
            for name, value in self.step_headers.get(step, {}).items():
                key = _canonical(name)
                if value is None:
                    merged.pop(key, None)
                else:
                    merged[key] = value
            resolved[step] = merged
        return resolved

    @property
    def header_plan(self) -> dict[str, dict[str, bool]]:
        """Check the same resolved headers that the compiled script sends, including drops."""
        names = sorted(
            {
                _canonical(name)
                for layer in (self.headers, *self.step_headers.values())
                for name in layer
            }
        )
        return {
            step: {name: name in headers for name in names}
            for step, headers in self.effective_headers.items()
        }

    @model_validator(mode="after")
    def bounded(self):
        if self.warmup_seconds >= self.duration_seconds or self.pre_allocated_vus > self.max_vus:
            raise ValueError("CHAIN_CONFIGURATION_INVALID")
        # The echo faults never see a chain request, so configuring them is a mistake.
        echo_only = (
            self.faults.error_every,
            self.faults.limit_per_second,
            self.faults.timeout_every,
            self.faults.close_every,
            self.faults.delay_ms,
        )
        if any(echo_only):
            raise ValueError("CHAIN_CONFIGURATION_INVALID")
        return self


def compile_chain(spec: ChainSpec) -> CompiledScript:
    """Configuration is data; only the validated origin, namespace and integers are interpolated."""
    config = json.dumps(
        {
            "base": spec.url,
            "namespace": spec.namespace,
            "authMode": spec.faults.auth_mode,
            "stepHeaders": spec.effective_headers,
        },
        ensure_ascii=True,
    )
    source = f"""import http from 'k6/http';
import {{ Counter, Trend }} from 'k6/metrics';
const CONFIG = {config};
const started = new Counter('pts_http_start');
const completed = new Trend('pts_http_complete');
const results = new Counter('pts_http_result');
const chainStarted = new Counter('pts_chain_start');
const chainCompleted = new Trend('pts_chain_complete');
export const options = {{
  scenarios: {{load: {{executor:'constant-arrival-rate',
    rate:{spec.rate_chains_per_s}, timeUnit:'1s', duration:'{spec.duration_seconds}s',
    preAllocatedVUs:{spec.pre_allocated_vus}, maxVUs:{spec.max_vus}, gracefulStop:'5s'}}}},
  maxRedirects: 0,
  systemTags: [],
}};
// One request of the chain. Its start, completion and result points carry the step, and a
// response counts as a success only when it is an HTTP 200 with business code 0.
function call(step, method, path, body, headers) {{
  started.add(1, {{step}});
  // Step headers are already resolved. The engine owns credentials and body type.
  const merged = Object.assign({{}}, CONFIG.stepHeaders[step], headers);
  const params = {{redirects: 0, timeout: '3s', headers: merged}};
  const response = method === 'POST' ? http.post(path, body, params) : http.get(path, params);
  const answered = response.status > 0;
  let payload = null;
  if (answered) {{ try {{ payload = response.json(); }} catch (error) {{ payload = null; }} }}
  const ok = answered && response.status === 200 && payload !== null && payload.code === 0;
  const outcome = !answered ? (response.error_code === 1050 ? 'timeout' : 'failed')
    : response.status !== 200 ? 'failed' : ok ? 'success' : 'biz_failed';
  completed.add(Math.round(response.timings.duration * 1000),
    {{step, outcome, answered: answered ? '1' : '0'}});
  const result = answered ? 'status:' + response.status : 'error:' + response.error_code;
  results.add(1, {{step, result}});
  return ok ? payload.data : null;
}}
export default function () {{
  const at = Date.now();
  chainStarted.add(1);
  // The chain stops at its first failed step: a business failure ends it like an HTTP error.
  let outcome = 'success';
  const login = call('login', 'POST', CONFIG.base + '/v1/login?namespace=' + CONFIG.namespace,
    '{{"username":"alice","password":"fixture-password"}}', {{'Content-Type': 'application/json'}});
  if (login === null) {{
    outcome = 'failed';
  }} else {{
    // The credential of the login travels as the Mock's auth mode asks: a bearer token,
    // opaque or a JWT, or an API key in its own header.
    const auth = CONFIG.authMode === 'apikey' ? {{'X-API-Key': login.token}}
      : {{Authorization: 'Bearer ' + login.token}};
    const json = Object.assign({{'Content-Type': 'application/json'}}, auth);
    const order = call('order', 'POST', CONFIG.base + '/v1/orders?namespace=' + CONFIG.namespace,
      '{{"symbol":"BTCUSDT","quantity":"1"}}', json);
    if (order === null) {{
      outcome = 'failed';
    }} else {{
      const path = CONFIG.base + '/v1/orders/' + order.orderId;
      const query = call('query', 'GET', path + '?namespace=' + CONFIG.namespace, '', auth);
      const cancel = query === null ? null
        : call('cancel', 'POST', path + '/cancel?namespace=' + CONFIG.namespace, '', auth);
      if (cancel === null) outcome = 'failed';
    }}
  }}
  chainCompleted.add(Math.round((Date.now() - at) * 1000), {{outcome}});
}}
export function handleSummary(data) {{
  return {{'result.json': JSON.stringify({{engine: 'k6',
    requests: data.metrics.http_reqs?.values?.count ?? null,
    dropped: data.metrics.dropped_iterations?.values?.count ?? 0,
    iterations: data.metrics.iterations?.values?.count ?? null}})}};
}}
"""
    return CompiledScript("script.js", source)


def validate_chain_summary(content: str, exit_code: int) -> dict | None:
    """The engine's own counts, or None when they are missing, malformed or not a clean exit."""
    return k6_summary(content, exit_code, _SUMMARY_KEYS)


@dataclass
class StepStats:
    """What the client saw for one step of the chain."""

    sent: int = 0
    success: int = 0
    failed: int = 0
    biz_failed: int = 0
    timeout: int = 0
    # Raw completion durations in time order, in microseconds.
    durations: list[int] = field(default_factory=list)
    # What the client observed per request: answered statuses and error codes, with counts.
    results: dict[str, int] = field(default_factory=dict)

    def freeze(self) -> "StepStats":
        return StepStats(
            self.sent,
            self.success,
            self.failed,
            self.biz_failed,
            self.timeout,
            tuple(self.durations),
            dict(self.results),
        )


@dataclass(frozen=True)
class ChainRun:
    batches: tuple[MetricBatch, ...]
    metrics: Aggregate
    # The chain as one transaction per iteration, on a Recorder of its own.
    transaction_batches: tuple[MetricBatch, ...]
    transactions: Aggregate
    steps: dict[str, StepStats]
    # Raw durations of the chains that ended in success and in failure, in microseconds.
    chain_success_us: tuple[int, ...]
    chain_failed_us: tuple[int, ...]
    # Logins started, per second in time order, for the steady chain rate; and their total.
    login_starts: tuple[tuple[datetime, int], ...]
    logins: int
    incomplete: bool


def collect_chain_metrics(
    path: Path, recorder: Recorder, transactions: Recorder, operation: str, *, summary: dict
) -> ChainRun:
    """Turn the engine's sample file into per-second schema v2 batches for requests and chains.

    Every request is scheduled and sent when written and completed with its outcome; a
    business failure is a failed request to the metrics contract. Every chain is one
    transaction: scheduled and sent with its login and completed with its last step.
    """
    incomplete = False
    samples = []
    steps = {step: StepStats() for step in STEPS}
    chain_success, chain_failed = [], []
    logins_by_second: dict[datetime, int] = {}
    try:
        for at, metric, value, tags in samples_from(path, _SAMPLE_METRICS):
            if metric.startswith("pts_http_"):
                step = tags.get("step")
                if step not in STEPS:
                    raise ValueError("METRIC_SAMPLE_INVALID")
                if metric == "pts_http_complete" and tags.get("outcome") not in _OUTCOMES:
                    raise ValueError("METRIC_SAMPLE_INVALID")
                if metric == "pts_http_result":
                    key = tags.get("result")
                    if value != 1 or not isinstance(key, str) or not _RESULT_KEY.fullmatch(key):
                        raise ValueError("METRIC_SAMPLE_INVALID")
                    results = steps[step].results
                    results[key] = results.get(key, 0) + 1
                    continue
            if (
                (metric in {"pts_http_start", "pts_chain_start"} and value != 1)
                or (
                    metric == "pts_chain_complete"
                    and tags.get("outcome") not in ("success", "failed")
                )
                or (metric == "dropped_iterations" and value == 0)
            ):
                raise ValueError("METRIC_SAMPLE_INVALID")
            samples.append((at, metric, value, tags))
    except (OSError, TypeError, ValueError):
        incomplete = True

    def flush(second):
        return recorder.flush_before(second), transactions.flush_before(second)

    batches, transaction_batches = [], []
    cutoff = None
    samples.sort(key=lambda sample: sample[0])
    for at, metric, value, tags in samples:
        second = at.replace(microsecond=0)
        if cutoff is None:
            cutoff = second
        elif second > cutoff:
            request_batch, transaction_batch = flush(second)
            batches.append(request_batch)
            transaction_batches.append(transaction_batch)
            cutoff = second
        if metric == "pts_http_start":
            recorder.record_scheduled(at, operation)
            recorder.record_sent(at, operation)
            steps[tags["step"]].sent += 1
            if tags["step"] == "login":
                logins_by_second[second] = logins_by_second.get(second, 0) + 1
        elif metric == "pts_http_complete":
            # The metrics contract knows success, failed and timeout; a business failure fails.
            outcome = tags["outcome"]
            recorder.record_completed(
                at, operation, "failed" if outcome == "biz_failed" else outcome, value
            )
            stats = steps[tags["step"]]
            stats.durations.append(value)
            if outcome == "biz_failed":
                stats.biz_failed += 1
            else:
                setattr(stats, outcome, getattr(stats, outcome) + 1)
        elif metric == "pts_chain_start":
            transactions.record_scheduled(at, operation, metric_kind="transaction")
            transactions.record_sent(at, operation, metric_kind="transaction")
        elif metric == "pts_chain_complete":
            failed = tags["outcome"] == "failed"
            transactions.record_completed(
                at, operation, "failed" if failed else "success", value, metric_kind="transaction"
            )
            (chain_failed if failed else chain_success).append(value)
        else:
            # One iteration represents a whole chain, not any of its individual requests.
            transactions.record_scheduled(at, operation, metric_kind="transaction", count=value)
            transactions.record_dropped(at, operation, metric_kind="transaction", count=value)
    if cutoff is not None:
        request_batch, transaction_batch = flush(cutoff + timedelta(seconds=1))
        batches.append(request_batch)
        transaction_batches.append(transaction_batch)
    metrics, transaction_metrics = aggregate(batches), aggregate(transaction_batches)
    logins = sum(logins_by_second.values())
    # Every started request completed, every iteration logged in and ended its chain.
    incomplete |= (
        metrics.incomplete
        or transaction_metrics.incomplete
        or metrics.sent != summary["requests"]
        or metrics.completed != summary["requests"]
        or steps["login"].sent != summary["iterations"]
        or logins != summary["iterations"]
        or transaction_metrics.sent != logins
        or transaction_metrics.completed != logins
        or transaction_metrics.dropped != summary["dropped"]
        or len(chain_success) + len(chain_failed) != logins
        or any(
            stats.sent != len(stats.durations)
            or stats.sent != sum(stats.results.values())
            or stats.success + stats.biz_failed != stats.results.get("status:200", 0)
            or stats.timeout != stats.results.get("error:1050", 0)
            for stats in steps.values()
        )
    )
    if incomplete:
        metrics = mark_loss(batches)
        transaction_metrics = mark_loss(transaction_batches)
    return ChainRun(
        tuple(batches),
        metrics,
        tuple(transaction_batches),
        transaction_metrics,
        {step: stats.freeze() for step, stats in steps.items()},
        tuple(chain_success),
        tuple(chain_failed),
        tuple(sorted(logins_by_second.items())),
        logins,
        incomplete,
    )


@dataclass(frozen=True)
class ChainResult:
    status: str
    exit_code: int | None
    error: str | None
    wall_seconds: float
    cpu_seconds: float
    max_rss_bytes: int
    run: ChainRun | None


def run_chain(
    spec: ChainSpec,
    executable,
    workdir,
    recorder: Recorder,
    transactions: Recorder,
    *,
    cancel_event=None,
    ca_pem=None,
) -> ChainResult:
    """Run one order-chain stage with dedicated Recorders; never reuse the directory."""
    workdir = Path(workdir).resolve()
    if workdir.exists():
        raise ValueError("RUN_DIRECTORY_EXISTS")
    executable = Path(executable).resolve()
    verify_engine("k6", executable)
    pem = authority_pem(spec.tls, ca_pem)
    workdir.mkdir(mode=0o700)
    extra_env = authority_env(workdir, pem)
    script = workdir / "script.js"
    script.write_text(compile_chain(spec).source)
    script.chmod(0o600)
    (workdir / "k6-config.json").write_text("{}")
    command = (
        str(executable),
        "run",
        "--quiet",
        "--no-color",
        "--config",
        "k6-config.json",
        "--out",
        f"json={METRIC_FILE}",
        "script.js",
    )
    outcome = run_process(
        command,
        workdir,
        spec.duration_seconds + 30,
        cancel_event,
        discard_output=True,
        extra_env=extra_env,
    )
    base = dict(
        exit_code=outcome.returncode,
        wall_seconds=outcome.duration_seconds,
        cpu_seconds=outcome.cpu_seconds,
        max_rss_bytes=outcome.max_rss_bytes,
        run=None,
    )
    if outcome.status != "EXITED":
        return ChainResult(
            outcome.status if outcome.status in {"TIMED_OUT", "CANCELED"} else "FAILED",
            error=outcome.status,
            **base,
        )
    try:
        summary = validate_chain_summary(read_summary(workdir), outcome.returncode)
    except (OSError, UnicodeError):
        summary = None
    if summary is None:
        return ChainResult("FAILED", error="SUMMARY_INVALID", **base)
    run = collect_chain_metrics(
        workdir / METRIC_FILE, recorder, transactions, spec.operation, summary=summary
    )
    return ChainResult(
        "FAILED" if run.incomplete else "COMPLETED",
        error="METRICS_INCOMPLETE" if run.incomplete else None,
        **(base | {"run": run}),
    )


@dataclass(frozen=True)
class ChainVerdict:
    verdict: str
    chains_per_s: float | None
    deviation: float
    dropped: int
    reason: str | None
    # The per-step conversion rates, and for a seeded failure rate the observed order
    # failure rate with its confidence interval and the configured rate.
    funnel: dict | None = None


def judge_chain(spec: ChainSpec, run: ChainRun, mock: dict | None) -> ChainVerdict:
    """Decide the chain gate against the Mock's independent counts.

    The Mock must have received every request of every step and answered as many as the
    client counted as successes; a disagreement is INCONCLUSIVE. A chain continues only
    past a successful step, so each step's requests equal the previous step's successes,
    and every failed chain ends at exactly one failed step. With a seeded failure rate the
    business failures are a binomial sample of the order attempts, so the configured rate
    must lie inside the confidence interval of the observed one.
    """
    steps = run.steps
    funnel = {"conversion": conversion(steps)}

    def verdict(value, reason, rate=None):
        deviation = abs(rate - spec.rate_chains_per_s) / spec.rate_chains_per_s if rate else 0.0
        return ChainVerdict(value, rate, deviation, run.transactions.dropped, reason, funnel)

    if run.incomplete or run.metrics.incomplete or run.transactions.incomplete:
        return verdict(INCONCLUSIVE, "METRICS_INCOMPLETE")
    chains_per_s, seconds = chain_rate(run, warmup_seconds=spec.warmup_seconds)
    if seconds < MIN_STEADY_SECONDS:
        return verdict(INCONCLUSIVE, "STEADY_WINDOW_TOO_SHORT", chains_per_s)
    if not isinstance(mock, dict):
        return verdict(INCONCLUSIVE, "MOCK_TRUTH_MISSING", chains_per_s)
    truth = mock.get("chain")
    received = truth.get("received") if isinstance(truth, dict) else None
    if (
        not valid_counts(received, *STEPS)
        or not valid_counts(truth.get("answered"), *STEPS)
        or not valid_counts(
            truth,
            "biz_error",
            "bad_credentials",
            "already_cancelled",
            "unauthorized",
            "auth_fault",
            "not_found",
        )
    ):
        return verdict(INCONCLUSIVE, "MOCK_COUNT_MISMATCH", chains_per_s)
    reason = tls_truth_reason(spec.tls, mock, sum(received[step] for step in STEPS))
    if reason:
        return verdict(INCONCLUSIVE, reason, chains_per_s)
    for step in STEPS:
        ours, theirs = steps[step], truth["received"][step]
        if (
            abs(theirs - ours.sent) > MAX_COUNT_ERROR * ours.sent
            or abs(truth["answered"][step] - ours.success) > MAX_COUNT_ERROR * ours.success
        ):
            return verdict(INCONCLUSIVE, "MOCK_COUNT_MISMATCH")
    # Every configured header reaches exactly the steps the plan says: the Mock counts the
    # requests of each step that carried it, and a count it did not make cannot be checked.
    watched = truth.get("headers", {})
    for step, plan in spec.header_plan.items():
        if not plan or not steps[step].sent:
            continue
        counts = watched.get(step) if isinstance(watched, dict) else None
        if not valid_counts(counts, *plan):
            return verdict(INCONCLUSIVE, "MOCK_COUNT_MISMATCH", chains_per_s)
        for name, sent in plan.items():
            seen = counts[name]
            expected = steps[step].sent if sent else 0
            if abs(seen - expected) > MAX_COUNT_ERROR * max(expected, 1):
                return verdict(FAIL, "HEADER_INHERITANCE", chains_per_s)
    if (
        steps["order"].sent != steps["login"].success
        or steps["query"].sent != steps["order"].success
        or steps["cancel"].sent != steps["query"].success
    ):
        return verdict(FAIL, "CHAIN_BROKEN", chains_per_s)
    failures = sum(stats.failed + stats.biz_failed + stats.timeout for stats in steps.values())
    if len(run.chain_failed_us) != failures or len(run.chain_success_us) + failures != run.logins:
        return verdict(FAIL, "CHAIN_OUTCOME", chains_per_s)
    # Every refusal after the login must be one the Mock injected: the client always sends
    # the credential it was given, so a refusal without an injected fault is its mistake.
    auth_every = spec.faults.auth_fault_every
    expected_rejections = steps["login"].success // auth_every if auth_every else 0
    # These scenarios only inject failures at order placement. Matching counters
    # for a bad login, wrong order ID or unexpected transport failure still fail.
    if (
        failures != truth["auth_fault"] + truth["biz_error"]
        or truth["auth_fault"] != expected_rejections
        or steps["order"].results.get("status:401", 0) != expected_rejections
        or steps["order"].biz_failed != truth["biz_error"]
        or steps["login"].failed != truth["bad_credentials"]
        or steps["cancel"].biz_failed != truth["already_cancelled"]
        or sum(
            stats.results.get("status:401", 0) for step, stats in steps.items() if step != "login"
        )
        != truth["unauthorized"]
        or truth["unauthorized"] != truth["auth_fault"]
        or sum(stats.results.get("status:404", 0) for stats in steps.values()) != truth["not_found"]
    ):
        return verdict(FAIL, "FAULT_COUNT_MISMATCH", chains_per_s)
    # Auth failures never reach the order handler. Deterministic failures short-circuit
    # the random draw, so neither population belongs in the binomial estimate.
    order = steps["order"]
    attempts = order.success + order.biz_failed
    every, rate_bp = spec.faults.biz_error_every, spec.faults.biz_error_rate_bp
    forced = attempts // every if every else 0
    if order.biz_failed < forced or (not rate_bp and order.biz_failed != forced):
        return verdict(FAIL, "FAULT_COUNT_MISMATCH", chains_per_s)
    if rate_bp:
        trials = attempts - forced
        random_failures = order.biz_failed - forced
        if not trials:
            return verdict(INCONCLUSIVE, "FUNNEL_NO_SAMPLES", chains_per_s)
        low, high = wilson_interval(random_failures, trials)
        funnel["order_failure"] = {
            "failures": random_failures,
            "attempts": trials,
            "observed": random_failures / trials,
            "interval": [low, high],
            "configured": rate_bp / 10_000,
        }
        if not low <= rate_bp / 10_000 <= high:
            return verdict(FAIL, "FUNNEL_ESTIMATE", chains_per_s)
    if run.transactions.dropped:
        return verdict(FAIL, "DROPPED_ITERATIONS", chains_per_s)
    if abs(chains_per_s - spec.rate_chains_per_s) > MAX_DEVIATION * spec.rate_chains_per_s:
        return verdict(FAIL, "RATE_DEVIATION", chains_per_s)
    return verdict(PASS, None, chains_per_s)


def chain_rate(run: ChainRun, *, warmup_seconds: int) -> tuple[float, int]:
    """Chains per second over the steady window, and the window's length in whole seconds.

    The window runs from `warmup_seconds` after the first login to the last full second;
    its length comes from the span, so a second without logins counts as zero.
    """
    if not run.login_starts:
        return 0.0, 0
    first, last = run.login_starts[0][0], run.login_starts[-1][0]
    start, end = first + timedelta(seconds=warmup_seconds), last - timedelta(seconds=1)
    seconds = max(0, int((end - start).total_seconds()) + 1)
    if not seconds:
        return 0.0, 0
    logins = sum(count for second, count in run.login_starts if start <= second <= end)
    return logins / seconds, seconds
