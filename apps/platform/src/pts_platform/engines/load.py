"""k6 load against the loopback fixture, bounded by the local safety quota."""

import json
import math
import re
from bisect import bisect_left
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Annotated, Literal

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
    unique_batches,
)
from pts_platform.metrics.contract import Operation

from .compiler import CompiledScript
from .delay import MAX_DELAY_MS, DelayCheck, check_delays, valid_delays
from .models import SmokeSpec
from .process import run_process
from .samples import k6_summary, mark_loss, read_summary, samples_from
from .smoke import verify_engine
from .snapshot_metrics import METRIC_FILE
from .tls import authority_env, authority_pem, tls_truth_reason
from .truth import valid_counts

# V1.2 19.2: the initial local quota is 500 RPS per run; higher load needs explicit authorization.
MAX_RATE_RPS = 500
MAX_DURATION_SECONDS = 120
MIN_STEADY_SECONDS = 10
MAX_DEVIATION = 0.05
MAX_COUNT_ERROR = 0.001
MAX_FAULT_VALUE = 1_000_000
MAX_SEED = 2147483647
# Load profiles beyond the fixed rate. Stairs hold each level for its hold seconds after a
# ramp; a spike rises from a baseline and falls back. A level is measured a moment after it
# is reached, so the ramp does not count as the level.
MAX_STAGES = 6
MIN_STAGE_HOLD_SECONDS = 10
MIN_RAMP_SECONDS = 1
MAX_RAMP_SECONDS = 5
MIN_SPIKES = 2
MAX_SPIKES = 6
MIN_SPIKE_SECONDS = 3
MIN_BASELINE_HOLD_SECONDS = 5
SETTLE_SECONDS = 2
SPIKE_SETTLE_SECONDS = 1
_SAMPLE_METRICS = frozenset(
    {"pts_http_start", "pts_http_complete", "pts_http_result", "dropped_iterations"}
)
_SUMMARY_KEYS = {"engine", "requests", "failed", "dropped", "iterations"}
# A result is the status the Mock answered with, or the k6 error code the client saw instead.
_RESULT_KEY = re.compile(r"(?:status:[1-5]\d\d|error:\d{1,4})")


class HttpFaults(BaseModel):
    """Mock faults for one namespace; zero disables the fault."""

    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    error_every: Annotated[StrictInt, Field(ge=0, le=MAX_FAULT_VALUE)] = 0
    error_status: Annotated[StrictInt, Field(ge=400, le=599)] = 500
    limit_per_second: Annotated[StrictInt, Field(ge=0, le=MAX_FAULT_VALUE)] = 0
    timeout_every: Annotated[StrictInt, Field(ge=0, le=MAX_FAULT_VALUE)] = 0
    close_every: Annotated[StrictInt, Field(ge=0, le=MAX_FAULT_VALUE)] = 0
    # Every n-th order attempt of the chain fails with a business code in an HTTP 200.
    biz_error_every: Annotated[StrictInt, Field(ge=0, le=MAX_FAULT_VALUE)] = 0
    # The chance in basis points that an order attempt fails with a business code, drawn
    # per attempt from the seed.
    biz_error_rate_bp: Annotated[StrictInt, Field(ge=0, le=10_000)] = 0
    # How the chain authenticates after the login, and how often a login hands out a
    # credential the Mock then rejects: an expired JWT or a revoked API key.
    auth_mode: Literal["bearer", "jwt", "apikey"] = "bearer"
    auth_fault_every: Annotated[StrictInt, Field(ge=0, le=MAX_FAULT_VALUE)] = 0
    # Up to eight request headers the Mock counts per step of the chain, by canonical name.
    watch_headers: Annotated[tuple[StrictStr, ...], Field(max_length=8)] = ()

    @field_validator("watch_headers")
    @classmethod
    def watched_names_are_tokens(cls, value):
        if any(not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", name) for name in value) or len(
            {name.lower() for name in value}
        ) != len(value):
            raise ValueError("LOAD_CONFIGURATION_INVALID")
        return value

    delay_ms: Annotated[StrictInt, Field(ge=0, le=MAX_DELAY_MS)] = 0
    # A distribution draws every delay anew around the mean delay_ms; empty keeps it fixed.
    delay_dist: Literal["", "exponential"] = ""
    seed: Annotated[StrictInt, Field(ge=0, le=MAX_SEED)] = 0

    @model_validator(mode="after")
    def consistent_faults(self):
        if (self.delay_dist and not self.delay_ms) or (
            self.auth_fault_every and self.auth_mode == "bearer"
        ):
            raise ValueError("LOAD_CONFIGURATION_INVALID")
        return self


class LoadSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    url: Annotated[StrictStr, Field(max_length=512)]
    rate_rps: Annotated[StrictInt, Field(ge=1, le=MAX_RATE_RPS)]
    duration_seconds: Annotated[StrictInt, Field(ge=5, le=MAX_DURATION_SECONDS)]
    warmup_seconds: Annotated[StrictInt, Field(ge=0)] = 5
    pre_allocated_vus: Annotated[StrictInt, Field(ge=1, le=100)] = 10
    max_vus: Annotated[StrictInt, Field(ge=1, le=500)] = 50
    method: Literal["GET", "POST"] = "GET"
    faults: HttpFaults = HttpFaults()
    operation: Operation = "echo"
    # Beyond the fixed rate: stairs of held levels, or spikes over a baseline. For those
    # `rate_rps` is the peak rate and the duration follows from the profile.
    profile: Literal["fixed", "stages", "spike"] = "fixed"
    stages: tuple[tuple[StrictInt, StrictInt], ...] = ()
    baseline_rps: Annotated[StrictInt, Field(ge=0, le=MAX_RATE_RPS)] = 0
    spike_rps: Annotated[StrictInt, Field(ge=0, le=MAX_RATE_RPS)] = 0
    spike_seconds: Annotated[StrictInt, Field(ge=0, le=MAX_DURATION_SECONDS)] = 0
    interval_seconds: Annotated[StrictInt, Field(ge=0, le=MAX_DURATION_SECONDS)] = 0
    spikes: Annotated[StrictInt, Field(ge=0, le=MAX_SPIKES)] = 0
    ramp_seconds: Annotated[StrictInt, Field(ge=MIN_RAMP_SECONDS, le=MAX_RAMP_SECONDS)] = 1

    @model_validator(mode="before")
    @classmethod
    def duration_follows_the_profile(cls, data):
        # This runs before Pydantic's field validation. Never multiply untrusted sequences.
        if not isinstance(data, dict):
            return data
        if data.get("profile") == "stages":
            stages, ramp = data.get("stages"), data.get("ramp_seconds", 1)
            if (
                isinstance(stages, (list, tuple))
                and len(stages) <= MAX_STAGES
                and type(ramp) is int
                and all(
                    isinstance(step, (list, tuple)) and len(step) == 2 and type(step[1]) is int
                    for step in stages
                )
            ):
                return dict(data, duration_seconds=sum(ramp + hold for _, hold in stages))
        elif data.get("profile") == "spike":
            count, interval = data.get("spikes"), data.get("interval_seconds")
            if type(count) is int and type(interval) is int and 0 <= count <= MAX_SPIKES:
                return dict(data, duration_seconds=count * interval)
        return data

    @property
    def baseline_hold(self) -> int:
        """Seconds the baseline is held between two spikes."""
        return self.interval_seconds - self.spike_seconds - 2 * self.ramp_seconds

    @property
    def levels(self) -> tuple[tuple[int, int], ...]:
        """The profile as k6 stages: (target rate, seconds) in order."""
        if self.profile == "stages":
            return tuple(
                level
                for rate, hold in self.stages
                for level in ((rate, self.ramp_seconds), (rate, hold))
            )
        if self.profile == "spike":
            return tuple(
                level
                for _ in range(self.spikes)
                for level in (
                    (self.spike_rps, self.ramp_seconds),
                    (self.spike_rps, self.spike_seconds),
                    (self.baseline_rps, self.ramp_seconds),
                    (self.baseline_rps, self.baseline_hold),
                )
            )
        return ()

    @property
    def profile_windows(self) -> tuple[tuple[str, int, int, int], ...]:
        """Where each level is measured: (name, start second, end second, expected rate).

        Seconds count from the first request. A window opens once its level has settled
        and closes where the level ends.
        """
        windows, at = [], 0
        if self.profile == "stages":
            for index, (rate, hold) in enumerate(self.stages, 1):
                reached = at + self.ramp_seconds
                windows.append((f"stage-{index}", reached + SETTLE_SECONDS, reached + hold, rate))
                at = reached + hold
        elif self.profile == "spike":
            for index in range(1, self.spikes + 1):
                reached = at + self.ramp_seconds
                windows.append(
                    (
                        f"spike-{index}",
                        reached + SPIKE_SETTLE_SECONDS,
                        reached + self.spike_seconds,
                        self.spike_rps,
                    )
                )
                windows.append(
                    (
                        f"baseline-{index}",
                        at + self.interval_seconds - self.baseline_hold + SETTLE_SECONDS,
                        at + self.interval_seconds,
                        self.baseline_rps,
                    )
                )
                at += self.interval_seconds
        return tuple(windows)

    @property
    def tls(self) -> bool:
        """Whether the Mock is reached over TLS, which the https scheme alone decides."""
        return self.url.startswith("https://")

    @field_validator("url")
    @classmethod
    def echo_fixture_only(cls, value):
        # Reuse the smoke fixture rules: loopback only, known path, a single namespace.
        if not SmokeSpec.describes(value):
            raise ValueError("LOAD_TARGET_NOT_ALLOWED")
        if "/v1/echo?namespace=" not in value:
            raise ValueError("LOAD_TARGET_NOT_ALLOWED")
        return value

    @model_validator(mode="after")
    def bounded(self):
        if self.warmup_seconds >= self.duration_seconds or self.pre_allocated_vus > self.max_vus:
            raise ValueError("LOAD_CONFIGURATION_INVALID")
        # Go's transport repeats an idempotent request once when a reused connection was
        # closed, which would hide the close fault from a GET client.
        if self.faults.close_every and self.method != "POST":
            raise ValueError("LOAD_CONFIGURATION_INVALID")
        # Authentication, order faults and header watches are evaluated only by a chain.
        if (
            self.faults.auth_mode != "bearer"
            or self.faults.auth_fault_every
            or self.faults.biz_error_every
            or self.faults.biz_error_rate_bp
            or self.faults.watch_headers
        ):
            raise ValueError("LOAD_CONFIGURATION_INVALID")
        spike_fields = (
            self.baseline_rps,
            self.spike_rps,
            self.spike_seconds,
            self.interval_seconds,
            self.spikes,
        )
        if self.profile == "stages":
            rates = [rate for rate, _ in self.stages]
            valid = (
                not any(spike_fields)
                and 2 <= len(rates) <= MAX_STAGES
                and 1 <= rates[0]
                and all(a < b <= MAX_RATE_RPS for a, b in zip(rates[:-1], rates[1:], strict=True))
                and all(MIN_STAGE_HOLD_SECONDS <= hold for _, hold in self.stages)
                and self.rate_rps == rates[-1]
            )
        elif self.profile == "spike":
            valid = (
                not self.stages
                and 1 <= self.baseline_rps < self.spike_rps <= MAX_RATE_RPS
                and MIN_SPIKES <= self.spikes
                and MIN_SPIKE_SECONDS <= self.spike_seconds
                and self.baseline_hold >= MIN_BASELINE_HOLD_SECONDS
                and self.rate_rps == self.spike_rps
            )
        else:
            valid = not self.stages and not any(spike_fields)
        if not valid or (
            self.profile != "fixed"
            and self.duration_seconds != sum(seconds for _, seconds in self.levels)
        ):
            raise ValueError("LOAD_CONFIGURATION_INVALID")
        return self


def compile_load(spec: LoadSpec) -> CompiledScript:
    """Configuration is data; only the validated URL, method and integers are interpolated."""
    config = json.dumps({"url": spec.url, "method": spec.method}, ensure_ascii=True)
    if spec.profile == "fixed":
        executor = (
            f"executor:'constant-arrival-rate', rate:{spec.rate_rps}, timeUnit:'1s', "
            f"duration:'{spec.duration_seconds}s'"
        )
    else:
        # A profile ramps between its levels; each level is a target held for its seconds.
        start = spec.stages[0][0] if spec.profile == "stages" else spec.baseline_rps
        stages = ", ".join(
            f"{{target:{rate}, duration:'{seconds}s'}}" for rate, seconds in spec.levels
        )
        executor = (
            f"executor:'ramping-arrival-rate', startRate:{start}, timeUnit:'1s', stages:[{stages}]"
        )
    source = f"""import http from 'k6/http';
import {{ Counter, Trend }} from 'k6/metrics';
const CONFIG = {config};
const started = new Counter('pts_http_start');
const completed = new Trend('pts_http_complete');
const failed = new Counter('pts_failed');
const results = new Counter('pts_http_result');
export const options = {{
  scenarios: {{load: {{{executor}, preAllocatedVUs:{spec.pre_allocated_vus},
    maxVUs:{spec.max_vus}, gracefulStop:'5s'}}}},
  maxRedirects: 0,
  systemTags: [],
}};
export default function () {{
  started.add(1);
  const params = {{redirects: 0, timeout: '3s'}};
  const response = CONFIG.method === 'POST'
    ? http.post(CONFIG.url, '{{"n":1}}', params) : http.get(CONFIG.url, params);
  // k6 sets an error code on answered 4xx and 5xx too; only a zero status means no answer.
  const answered = response.status > 0;
  const ok = response.status === 200;
  const outcome = answered ? (ok ? 'success' : 'failed')
    : (response.error_code === 1050 ? 'timeout' : 'failed');
  completed.add(Math.round(response.timings.duration * 1000),
    {{outcome, answered: answered ? '1' : '0'}});
  failed.add(ok ? 0 : 1);
  const result = answered ? 'status:' + response.status : 'error:' + response.error_code;
  results.add(1, {{result}});
}}
export function handleSummary(data) {{
  return {{'result.json': JSON.stringify({{engine: 'k6',
    requests: data.metrics.http_reqs?.values?.count ?? null,
    failed: data.metrics.pts_failed?.values?.count ?? null,
    dropped: data.metrics.dropped_iterations?.values?.count ?? 0,
    iterations: data.metrics.iterations?.values?.count ?? null}})}};
}}
"""
    return CompiledScript("script.js", source)


def validate_load_summary(content: str, exit_code: int) -> dict | None:
    """The engine's own counts, or None when they are missing, malformed or not a clean exit."""
    return k6_summary(content, exit_code, _SUMMARY_KEYS)


@dataclass(frozen=True)
class LoadRun:
    batches: tuple[MetricBatch, ...]
    metrics: Aggregate
    # Raw completion durations in time order, for checks against the schema v2 buckets.
    durations: tuple[int, ...]
    # The durations of the requests that got an answer, the only ones a Mock delay can explain.
    answered: tuple[int, ...]
    # When each request started, in time order, for the windows of a load profile.
    start_times: tuple[datetime, ...]
    # What the client observed per request: answered statuses and error codes, with counts.
    results: dict[str, int]
    incomplete: bool


def collect_load_metrics(
    path: Path, recorder: Recorder, operation: str, *, summary: dict
) -> LoadRun:
    """Turn the engine's sample file into per-second schema v2 batches.

    Start, completion and dropped-iteration points are ordered by time and flushed one
    second at a time, so long runs never fill the Recorder's window buffer. Result points
    only count what the client observed per request. The run is incomplete when samples
    are missing or unreadable, exceed the bounds, or disagree with the engine's own summary.
    """
    incomplete = False
    samples = []
    results = {}
    try:
        for at, metric, value, tags in samples_from(path, _SAMPLE_METRICS):
            if metric == "pts_http_result":
                key = tags.get("result")
                if value != 1 or not isinstance(key, str) or not _RESULT_KEY.fullmatch(key):
                    raise ValueError("METRIC_SAMPLE_INVALID")
                results[key] = results.get(key, 0) + 1
                continue
            outcome = tags.get("outcome")
            if (
                (metric == "pts_http_start" and value != 1)
                or (
                    metric == "pts_http_complete"
                    and outcome not in ("success", "failed", "timeout")
                )
                or (metric == "dropped_iterations" and value == 0)
            ):
                raise ValueError("METRIC_SAMPLE_INVALID")
            samples.append((at, metric, value, outcome, tags.get("answered") == "1"))
    except (OSError, ValueError):
        incomplete = True

    durations = []
    answered = []
    starts = []
    batches = []
    cutoff = None
    samples.sort(key=lambda sample: sample[0])
    for at, metric, value, outcome, is_answer in samples:
        second = at.replace(microsecond=0)
        if cutoff is None:
            cutoff = second
        elif second > cutoff:
            batches.append(recorder.flush_before(second))
            cutoff = second
        if metric == "pts_http_start":
            recorder.record_scheduled(at, operation)
            recorder.record_sent(at, operation)
            starts.append(at)
        elif metric == "pts_http_complete":
            recorder.record_completed(at, operation, outcome, value)
            durations.append(value)
            if is_answer:
                answered.append(value)
        else:
            # A dropped iteration was scheduled by the executor but never started.
            recorder.record_scheduled(at, operation, count=value)
            recorder.record_dropped(at, operation, count=value)
    if cutoff is not None:
        batches.append(recorder.flush_before(cutoff + timedelta(seconds=1)))
    metrics = aggregate(batches)
    incomplete |= (
        metrics.incomplete
        or metrics.sent != metrics.completed
        or metrics.sent != summary["iterations"]
        or metrics.completed != summary["requests"]
        or metrics.failed != summary["failed"]
        or metrics.dropped != summary["dropped"]
        # Every completed request carries exactly one result point.
        or sum(results.values()) != metrics.completed
        or metrics.timeout != results.get("error:1050", 0)
        or metrics.success != results.get("status:200", 0)
    )
    if incomplete:
        metrics = mark_loss(batches)
    return LoadRun(
        batches=tuple(batches),
        metrics=metrics,
        durations=tuple(durations),
        answered=tuple(answered),
        start_times=tuple(starts),
        results=results,
        incomplete=incomplete,
    )


@dataclass(frozen=True)
class LoadResult:
    status: str
    exit_code: int | None
    error: str | None
    wall_seconds: float
    # Engine process tree: CPU time and peak resident memory from the OS accounting.
    cpu_seconds: float
    max_rss_bytes: int
    run: LoadRun | None


def run_load(
    spec: LoadSpec,
    executable,
    workdir,
    recorder: Recorder,
    *,
    cancel_event=None,
    ca_pem=None,
) -> LoadResult:
    """Run one fixed-rate k6 stage with a dedicated Recorder; never reuse the directory."""
    workdir = Path(workdir).resolve()
    if workdir.exists():
        raise ValueError("RUN_DIRECTORY_EXISTS")
    executable = Path(executable).resolve()
    verify_engine("k6", executable)
    pem = authority_pem(spec.tls, ca_pem)
    workdir.mkdir(mode=0o700)
    extra_env = authority_env(workdir, pem)
    script = workdir / "script.js"
    script.write_text(compile_load(spec).source)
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
    # Init, the stage itself and the five-second graceful stop.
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
        return LoadResult(
            outcome.status if outcome.status in {"TIMED_OUT", "CANCELED"} else "FAILED",
            error=outcome.status,
            **base,
        )
    try:
        summary = validate_load_summary(read_summary(workdir), outcome.returncode)
    except (OSError, UnicodeError):
        summary = None
    if summary is None:
        return LoadResult("FAILED", error="SUMMARY_INVALID", **base)
    run = collect_load_metrics(workdir / METRIC_FILE, recorder, spec.operation, summary=summary)
    return LoadResult(
        "FAILED" if run.incomplete else "COMPLETED",
        error="METRICS_INCOMPLETE" if run.incomplete else None,
        **(base | {"run": run}),
    )


@dataclass(frozen=True)
class SteadyWindow:
    seconds: int
    sent: int
    rps: float


def steady_window(batches, *, warmup_seconds: int) -> SteadyWindow:
    """Complete seconds from `warmup_seconds` after the first sample to the last full second."""
    sent_by_second = {}
    for batch in unique_batches(batches):
        for point in batch.points:
            if point.status_class == "all" and point.sent:
                sent_by_second[point.ts] = sent_by_second.get(point.ts, 0) + point.sent
    if not sent_by_second:
        return SteadyWindow(0, 0, 0.0)
    start = min(sent_by_second) + timedelta(seconds=warmup_seconds)
    end = max(sent_by_second) - timedelta(seconds=1)
    seconds = max(0, int((end - start).total_seconds()) + 1)
    sent = sum(count for second, count in sent_by_second.items() if start <= second <= end)
    return SteadyWindow(seconds, sent, sent / seconds if seconds else 0.0)


@dataclass(frozen=True)
class LoadVerdict:
    verdict: str
    steady_rps: float
    deviation: float
    dropped: int
    reason: str | None
    # The client's latencies against the Mock's distributed delays, when one was configured.
    delay: DelayCheck | None = None
    # For a profile, the rate measured in every window of it, in order.
    profile: tuple[dict, ...] = ()


def _faults_observed(spec: LoadSpec, received: int, statuses: dict, faults: dict) -> bool:
    """Compare explicitly configured sequence faults in the Mock's precedence order."""
    config = spec.faults
    close, timeout, error = config.close_every, config.timeout_every, config.error_every

    def hits(*intervals: int) -> int:
        # Each overlap occurs on multiples of the LCM. A zero disables that fault.
        period = math.lcm(*intervals)
        return received // period if period else 0

    # The Mock decides close, timeout, rate limit and error in that order.
    closed = hits(close)
    timed_out = hits(timeout) - hits(close, timeout)
    errors = hits(error) - hits(close, error) - hits(timeout, error) + hits(close, timeout, error)
    if faults["closed"] != closed or faults["timeout"] != timed_out:
        return False
    # A wall-clock rate limit can preempt a sequence error. Only requests that have
    # actually hit the limit can be missing from that sequence.
    limited = faults["rate_limited"]
    if (limited and not config.limit_per_second) or not 0 <= errors - faults["error"] <= limited:
        return False
    answered = received - faults["closed"] - faults["timeout"]
    if (
        config.limit_per_second
        and answered - limited > (spec.duration_seconds + 1) * config.limit_per_second
    ):
        return False
    expected_statuses = {"200": answered - limited - faults["error"], "429": limited}
    code = str(config.error_status)
    expected_statuses[code] = expected_statuses.get(code, 0) + faults["error"]
    return {key: n for key, n in expected_statuses.items() if n} == statuses


def judge_load(spec: LoadSpec, run: LoadRun, mock: dict | None) -> LoadVerdict:
    """Decide the P07 local gate: no dropped iterations and at most 5 % steady-state deviation.

    The Mock's own counts are the independent truth; without them, or when they disagree
    with the engine by more than 0.1 %, the measurement is INCONCLUSIVE rather than PASS.
    Every fault the Mock injected must be observed exactly once by the client: an answer
    with its status, a timeout or a closed connection. A profile is judged window by
    window: every level of it must be held within 5 % of its rate.
    """
    window = steady_window(run.batches, warmup_seconds=spec.warmup_seconds)
    metrics = run.metrics
    deviation = abs(window.rps - spec.rate_rps) / spec.rate_rps
    profile = []
    if spec.profile != "fixed":
        # Requests are counted from the first one, so the windows sit where k6's stages do.
        origin = run.start_times[0] if run.start_times else None
        for name, start, end, expected in spec.profile_windows:
            count = 0
            if origin is not None:
                low, high = origin + timedelta(seconds=start), origin + timedelta(seconds=end)
                count = bisect_left(run.start_times, high) - bisect_left(run.start_times, low)
            measured = count / (end - start)
            profile.append(
                {
                    "window": name,
                    "expected_rps": expected,
                    "measured_rps": round(measured, 4),
                    "deviation": round(abs(measured - expected) / expected, 6),
                }
            )
        window = SteadyWindow(
            window.seconds, window.sent, len(run.start_times) / spec.duration_seconds
        )
        deviation = max((entry["deviation"] for entry in profile), default=0.0)

    def verdict(value, reason, delay=None):
        return LoadVerdict(
            value, window.rps, deviation, metrics.dropped, reason, delay, tuple(profile)
        )

    statuses = {key[7:]: value for key, value in run.results.items() if key.startswith("status:")}
    errors = {int(key[6:]): value for key, value in run.results.items() if key.startswith("error:")}
    timeouts = errors.get(1050, 0)
    resets = sum(errors.values()) - timeouts

    if run.incomplete or run.metrics.incomplete:
        return verdict(INCONCLUSIVE, "METRICS_INCOMPLETE")
    if spec.profile == "fixed" and window.seconds < MIN_STEADY_SECONDS:
        return verdict(INCONCLUSIVE, "STEADY_WINDOW_TOO_SHORT")
    if not isinstance(mock, dict):
        return verdict(INCONCLUSIVE, "MOCK_TRUTH_MISSING")
    observed = mock.get("statuses")
    faults = mock.get("faults")
    if (
        not valid_counts(mock, "received", "completed", "failed")
        or not valid_counts(faults, "timeout", "closed", "error", "rate_limited")
        or not isinstance(observed, dict)
        or not valid_counts(observed, *observed)
        or any(
            not isinstance(code, str) or not re.fullmatch(r"[1-5][0-9]{2}", code)
            for code in observed
        )
    ):
        return verdict(INCONCLUSIVE, "MOCK_COUNT_MISMATCH")
    reason = tls_truth_reason(spec.tls, mock, mock["received"])
    if reason:
        return verdict(INCONCLUSIVE, reason)
    counted = (
        (mock["received"], metrics.sent),
        (mock["completed"], metrics.completed),
        # Timeouts and closed connections are client failures without an answer.
        (mock["failed"], metrics.failed - timeouts - resets),
    )
    if any(abs(truth - ours) > MAX_COUNT_ERROR * ours for truth, ours in counted):
        return verdict(INCONCLUSIVE, "MOCK_COUNT_MISMATCH")
    if (
        statuses != observed
        or timeouts != faults["timeout"]
        or resets != faults["closed"]
        or faults["error"] + faults["rate_limited"] != mock["failed"]
        or not _faults_observed(spec, mock["received"], statuses, faults)
    ):
        return verdict(FAIL, "FAULT_COUNT_MISMATCH")
    delay = None
    if spec.faults.delay_ms:
        answered = mock["completed"] - faults["timeout"] - faults["closed"]
        if not answered or len(run.answered) != answered:
            return verdict(INCONCLUSIVE, "MOCK_COUNT_MISMATCH")
        if spec.faults.delay_dist:
            if not valid_delays(mock.get("delays"), answered):
                return verdict(INCONCLUSIVE, "MOCK_COUNT_MISMATCH")
            delay = check_delays(run.answered, mock["delays"])
            if not delay.ok:
                return verdict(FAIL, "DELAY_NOT_OBSERVED", delay)
        elif sorted(run.answered)[answered // 2] < spec.faults.delay_ms * 1000:
            return verdict(FAIL, "DELAY_NOT_OBSERVED")
    if metrics.dropped:
        return verdict(FAIL, "DROPPED_ITERATIONS", delay)
    if deviation > MAX_DEVIATION:
        return verdict(FAIL, "PROFILE_DEVIATION" if profile else "RATE_DEVIATION", delay)
    return verdict(PASS, None, delay)
