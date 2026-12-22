"""WS connections and message control against the loopback WS fixture, bounded by the quota."""

import json
import math
import re
from dataclasses import dataclass
from datetime import timedelta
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
)
from pts_platform.metrics.contract import Operation

from .compiler import CompiledScript
from .delay import MAX_DELAY_MS, DelayCheck, check_delays, valid_delays
from .models import RESERVED
from .process import run_process
from .samples import k6_summary, mark_loss, read_summary, samples_from
from .smoke import verify_engine
from .snapshot_metrics import METRIC_FILE
from .tls import authority_env, authority_pem, tls_truth_reason
from .truth import valid_counts

# V1.2 19.2: the initial local quota is 1000 WS connections per run; L04 covers 100–1000 msg/s.
MAX_CONNECTIONS = 1000
MAX_RATE_MSG_S = 1000
MAX_DURATION_SECONDS = 120
MAX_FAULT_VALUE = 1_000_000
MAX_SEED = 2147483647
MAX_EVENTS_PER_ORDER = 100
# A tick faster than 10 ms would make the push rate, not the client, the bottleneck.
MIN_PUSH_EVERY_MS = 10
MAX_PUSH_EVERY_MS = 60_000
# V1.2 7: connections open at 500–2000 per second in stages; the local quota is 1000 of them.
MAX_CONNECT_RATE = 1000
# A reconnect waits at least 50 ms, so a storm of reconnects stays well below the quota.
MIN_RECONNECT_DELAY_MS = 50
MAX_RECONNECT_DELAY_MS = 60_000
# The Mock times a reconnect from its own close to the next login; the close frame, the
# handshake and the client's timer add a little on top of the configured delay.
RECONNECT_OVERHEAD_MS = (20.0, 0.02)
# Sequence numbers are per connection, so a dropped ack is invisible to the client only
# when it is the last one of its connection: at most one unobservable gap per connection.
MIN_STEADY_SECONDS = 10
MAX_DEVIATION = 0.05
MAX_COUNT_ERROR = 0.001
ACK_TIMEOUT_MS = 2000
DRAIN_MS = ACK_TIMEOUT_MS + 500
_WS_URL = re.compile(r"wss?://127\.0\.0\.1:([0-9]{1,5})/v1/ws\?namespace=([a-z0-9-]{1,64})")
_FLOW_METRICS = frozenset({"pts_ws_sent", "pts_ws_ack_ms", "pts_ws_ack_timeout"})
_STAT_METRICS = frozenset(
    {
        "pts_ws_ready",
        "pts_ws_connect_failed",
        "pts_ws_reconnect",
        "pts_ws_ack",
        "pts_ws_ping",
        "pts_ws_pong",
        "pts_ws_gap",
        "pts_ws_duplicate",
        "pts_ws_reordered",
        "pts_ws_close_client",
        "pts_ws_close_server",
        "pts_ws_unexpected",
        "pts_ws_order",
        "pts_ws_event",
        "pts_ws_tick",
        "pts_ws_event_bad",
        "pts_ws_event_gap",
        "pts_ws_gave_up",
        "pts_ws_server_ping",
    }
)
_TREND_METRICS = {
    "pts_ws_connect_ms": "connect_ms",
    "pts_ws_ping_ms": "ping_rtt_ms",
    "pts_ws_event_first_ms": "event_first_ms",
    "pts_ws_event_last_ms": "event_last_ms",
}
_SAMPLE_METRICS = _FLOW_METRICS | _STAT_METRICS | frozenset(_TREND_METRICS)
_SUMMARY_KEYS = {
    "engine",
    "ready",
    "connect_failed",
    "reconnects",
    "sent",
    "acks",
    "timeouts",
    "pings",
    "pongs",
    "gaps",
    "duplicates",
    "reordered",
    "server_closes",
    "client_closes",
    "orders",
    "events",
    "ticks",
    "bad_events",
    "event_gaps",
    "gave_up",
    "server_pings",
}


class WsFaults(BaseModel):
    """Mock faults for one namespace; zero disables the fault."""

    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    drop_every: Annotated[StrictInt, Field(ge=0, le=MAX_FAULT_VALUE)] = 0
    duplicate_every: Annotated[StrictInt, Field(ge=0, le=MAX_FAULT_VALUE)] = 0
    close_after: Annotated[StrictInt, Field(ge=0, le=MAX_FAULT_VALUE)] = 0
    reorder_every: Annotated[StrictInt, Field(ge=0, le=MAX_FAULT_VALUE)] = 0
    # The delay of every ack; a distribution draws it anew around the mean, empty keeps it fixed.
    delay_ms: Annotated[StrictInt, Field(ge=0, le=MAX_DELAY_MS)] = 0
    delay_dist: Literal["", "exponential"] = ""
    seed: Annotated[StrictInt, Field(ge=0, le=MAX_SEED)] = 0
    # Events the Mock pushes for a message that carries a clientOrderId; zero pushes none.
    events_per_order: Annotated[StrictInt, Field(ge=0, le=MAX_EVENTS_PER_ORDER)] = 0
    # Interval of the ticks the Mock pushes to every subscribed connection; zero pushes none.
    push_every_ms: Annotated[StrictInt, Field(ge=0, le=MAX_PUSH_EVERY_MS)] = 0
    # Interval of the Ping frames the Mock sends to every logged-in connection; zero sends none.
    server_ping_every_ms: Annotated[StrictInt, Field(ge=0, le=MAX_PUSH_EVERY_MS)] = 0

    @model_validator(mode="after")
    def periodic_rates_are_usable(self):
        if any(
            0 < value < MIN_PUSH_EVERY_MS
            for value in (self.push_every_ms, self.server_ping_every_ms)
        ):
            raise ValueError("WS_CONFIGURATION_INVALID")
        return self

    @model_validator(mode="after")
    def distributed_delay_needs_a_mean(self):
        if self.delay_dist and not self.delay_ms:
            raise ValueError("WS_CONFIGURATION_INVALID")
        return self


class WsSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    url: Annotated[StrictStr, Field(max_length=512)]
    namespace: Annotated[StrictStr, Field(pattern=r"^[a-z0-9-]{1,64}$")]
    connections: Annotated[StrictInt, Field(ge=1, le=MAX_CONNECTIONS)]
    rate_msg_s: Annotated[StrictInt, Field(ge=1, le=MAX_RATE_MSG_S)]
    duration_seconds: Annotated[StrictInt, Field(ge=5, le=MAX_DURATION_SECONDS)]
    heartbeat_seconds: Annotated[StrictInt, Field(ge=1, le=30)] = 20
    jitter_seconds: Annotated[StrictInt, Field(ge=0, le=5)] = 2
    faults: WsFaults = WsFaults()
    max_reconnects: Annotated[StrictInt, Field(ge=0, le=3)] = 3
    # Wait before the first reconnect; zero in the next field keeps every reconnect there.
    reconnect_delay_ms: Annotated[
        StrictInt, Field(ge=MIN_RECONNECT_DELAY_MS, le=MAX_RECONNECT_DELAY_MS)
    ] = 250
    # Each further reconnect waits twice as long, up to this cap; zero turns the growth off.
    reconnect_max_delay_ms: Annotated[StrictInt, Field(ge=0, le=MAX_RECONNECT_DELAY_MS)] = 0
    # Connections per second at the start of the run; zero opens them all at once.
    connect_rate_per_s: Annotated[StrictInt, Field(ge=0, le=MAX_CONNECT_RATE)] = 0
    operation: Operation = "ws_echo"

    @property
    def reconnect_delays(self) -> tuple[int, ...]:
        """The wait before each reconnect, one entry per reconnect the limit allows."""
        delays = []
        for attempt in range(self.max_reconnects):
            delay = self.reconnect_delay_ms
            if self.reconnect_max_delay_ms:
                delay = min(delay * 2**attempt, self.reconnect_max_delay_ms)
            delays.append(delay)
        return tuple(delays)

    @property
    def ramp_seconds(self) -> float:
        """From the first connection to the last one at the configured rate."""
        return (self.connections - 1) / self.connect_rate_per_s if self.connect_rate_per_s else 0.0

    @property
    def tls(self) -> bool:
        """Whether the Mock is reached over TLS, which the wss scheme alone decides."""
        return self.url.startswith("wss://")

    @field_validator("url")
    @classmethod
    def ws_fixture_only(cls, value):
        match = _WS_URL.fullmatch(value)
        valid = (
            match is not None and 1024 <= int(match[1]) <= 65535 and int(match[1]) not in RESERVED
        )
        if not valid:
            raise ValueError("WS_TARGET_NOT_ALLOWED")
        return value

    @model_validator(mode="after")
    def consistent(self):
        match = _WS_URL.fullmatch(self.url)
        if match is None or match[2] != self.namespace:
            raise ValueError("WS_NAMESPACE_MISMATCH")
        if self.jitter_seconds >= self.heartbeat_seconds:
            raise ValueError("WS_CONFIGURATION_INVALID")
        # The run lasts for the ramp and the configured duration together.
        if self.duration_seconds + self.ramp_seconds > MAX_DURATION_SECONDS:
            raise ValueError("WS_CONFIGURATION_INVALID")
        if 0 < self.reconnect_max_delay_ms < self.reconnect_delay_ms:
            raise ValueError("WS_CONFIGURATION_INVALID")
        return self


def compile_ws(spec: WsSpec) -> CompiledScript:
    """Configuration is data; only the validated URL and integers are interpolated."""
    config = json.dumps(
        {
            "url": spec.url,
            "durationMs": spec.duration_seconds * 1000,
            "heartbeatMs": spec.heartbeat_seconds * 1000,
            "jitterMs": spec.jitter_seconds * 1000,
            "intervalMs": spec.connections * 1000 / spec.rate_msg_s,
            "maxReconnects": spec.max_reconnects,
            "ackTimeoutMs": ACK_TIMEOUT_MS,
            "drainMs": DRAIN_MS,
            "eventsPerOrder": spec.faults.events_per_order,
            "connectStaggerMs": 1000 / spec.connect_rate_per_s if spec.connect_rate_per_s else 0,
            "rampMs": spec.ramp_seconds * 1000,
            "reconnectDelays": list(spec.reconnect_delays),
        },
        ensure_ascii=True,
    )
    source = f"""import exec from 'k6/execution';
import {{ WebSocket }} from 'k6/websockets';
import {{ Counter, Trend }} from 'k6/metrics';
const CONFIG = {config};
const ready = new Counter('pts_ws_ready');
const connectFailed = new Counter('pts_ws_connect_failed');
const connectMs = new Trend('pts_ws_connect_ms');
const reconnects = new Counter('pts_ws_reconnect');
const sent = new Counter('pts_ws_sent');
const acks = new Counter('pts_ws_ack');
const ackMs = new Trend('pts_ws_ack_ms');
const ackTimeout = new Counter('pts_ws_ack_timeout');
const pings = new Counter('pts_ws_ping');
const pongs = new Counter('pts_ws_pong');
const pingMs = new Trend('pts_ws_ping_ms');
const gaps = new Counter('pts_ws_gap');
const duplicates = new Counter('pts_ws_duplicate');
const reordered = new Counter('pts_ws_reordered');
const clientCloses = new Counter('pts_ws_close_client');
const serverCloses = new Counter('pts_ws_close_server');
const unexpected = new Counter('pts_ws_unexpected');
const orders = new Counter('pts_ws_order');
const events = new Counter('pts_ws_event');
const ticks = new Counter('pts_ws_tick');
const eventBad = new Counter('pts_ws_event_bad');
const eventGaps = new Counter('pts_ws_event_gap');
const eventFirstMs = new Trend('pts_ws_event_first_ms');
const eventLastMs = new Trend('pts_ws_event_last_ms');
const gaveUp = new Counter('pts_ws_gave_up');
const serverPings = new Counter('pts_ws_server_ping');
export const options = {{
  scenarios: {{ws: {{executor:'per-vu-iterations', vus:{spec.connections}, iterations:1,
    maxDuration:'{spec.duration_seconds + math.ceil(spec.ramp_seconds) + 30}s'}}}},
  systemTags: [],
}};
// k6 runs socket events and timers only while the VU is idle, so every action runs from
// a handler or a timer and the default function returns at once.
export default function () {{
  // Pace from one shared epoch. Allow VUs to register their timers before the
  // first connection so runtime startup skew cannot distort the ramp.
  const startAt = CONFIG.connectStaggerMs ? exec.scenario.startTime + 1000 : Date.now();
  const deadline = startAt + CONFIG.rampMs + CONFIG.durationMs;
  let lastSeq = 0, gapCount = 0, duplicateCount = 0, reorderCount = 0, attempts = 0, nextN = 0;
  // Sequence numbers a later ack jumped over; a reordered ack fills one, a lost one stays.
  const holes = new Set();
  const pending = new Map();
  // Orders exist only until the last configured event or the end of the connection.
  const openOrders = new Map();
  let lastEseq = 0, connectionBase = 0;
  let ws = null, opened = false, finalized = false;
  let lastPingAt = -1;
  let sendDelay = null, sendTimer = null, pingDelay = null, pingTimer = null;
  let openDelay = null, finishTimer = null;
  const clearTimers = () => {{
    if (sendDelay !== null) clearTimeout(sendDelay);
    if (pingDelay !== null) clearTimeout(pingDelay);
    if (openDelay !== null) clearTimeout(openDelay);
    if (sendTimer !== null) clearInterval(sendTimer);
    if (pingTimer !== null) clearInterval(pingTimer);
    sendDelay = sendTimer = pingDelay = pingTimer = openDelay = null;
  }};
  const finishConnection = () => {{
    clearTimers();
    for (const item of pending.values()) clearTimeout(item.timer);
    if (pending.size > 0) ackTimeout.add(pending.size);
    pending.clear();
    openOrders.clear();
    gapCount += holes.size; holes.clear();
  }};
  const finalize = () => {{
    if (finalized) return;
    finalized = true;
    if (finishTimer !== null) clearTimeout(finishTimer);
    if (gapCount > 0) gaps.add(gapCount);
    if (duplicateCount > 0) duplicates.add(duplicateCount);
    if (reorderCount > 0) reordered.add(reorderCount);
  }};
  const send = () => {{
    const now = Date.now();
    if (finalized || now >= deadline || ws.readyState !== 1) return;
    const id = ++nextN;
    const timer = setTimeout(() => {{
      if (pending.delete(id)) ackTimeout.add(1);
    }}, CONFIG.ackTimeoutMs);
    pending.set(id, {{at: now, timer}});
    const message = {{type:'msg', n:id}};
    if (CONFIG.eventsPerOrder > 0) {{
      message.clientOrderId = 'o-' + id;
      openOrders.set(message.clientOrderId, {{at: now, seen: 0}});
      orders.add(1);
    }}
    ws.send(JSON.stringify(message)); sent.add(1);
  }};
  const startSending = () => {{
    // Spread VUs over one interval. For sparse loads a full initial wait could
    // consume the entire run before even the first send.
    const stagger = (__VU - 1) * CONFIG.intervalMs / {spec.connections};
    if (Date.now() + stagger >= deadline) return;
    sendDelay = setTimeout(() => {{
      if (2 * CONFIG.intervalMs > CONFIG.durationMs) send();
      if (Date.now() + CONFIG.intervalMs < deadline) {{
        sendTimer = setInterval(send, CONFIG.intervalMs);
      }}
    }}, stagger);
  }};
  const startHeartbeat = () => {{
    const jitter = (__VU * 7919) % (CONFIG.jitterMs + 1);
    const ping = () => {{
      if (ws.readyState !== 1 || Date.now() >= deadline) return;
      lastPingAt = Date.now(); pings.add(1); ws.ping();
    }};
    // The first Ping lands one heartbeat plus jitter after the subscription.
    pingDelay = setTimeout(() => {{ ping(); pingTimer = setInterval(ping, CONFIG.heartbeatMs); }},
      CONFIG.heartbeatMs + jitter);
  }};
  const open = () => {{
    openDelay = null;
    if (finalized || Date.now() >= deadline) {{ finalize(); return; }}
    if (attempts > 0) reconnects.add(1);
    opened = false; lastPingAt = -1;
    // The Mock restarts its ack sequence on each connection, message IDs never restart.
    connectionBase = nextN; lastSeq = 0; lastEseq = 0;
    const startedAt = Date.now();
    ws = new WebSocket(CONFIG.url);
    ws.onerror = () => {{ if (!opened) connectFailed.add(1); }};
    ws.onopen = () => {{
      if (finalized) {{ ws.close(1000); return; }}
      opened = true; ready.add(1); connectMs.add(Date.now() - startedAt);
      // The client's name lets the Mock time each reconnect from the close it follows.
      ws.send(JSON.stringify({{type:'login', token:'fixture-token', client:'c-' + __VU}}));
    }};
    ws.onmessage = (event) => {{
      let message;
      try {{ message = JSON.parse(event.data); }} catch (_) {{ unexpected.add(1); return; }}
      if (!message || typeof message !== 'object') {{ unexpected.add(1); return; }}
      if (message.type === 'login_ok') {{
        ws.send(JSON.stringify({{type:'subscribe', channel:'orders'}})); return;
      }}
      if (message.type === 'subscribe_ok') {{ startSending(); startHeartbeat(); return; }}
      if (message.type === 'event') {{
        if (message.eseq !== lastEseq + 1) eventGaps.add(1);
        lastEseq = message.eseq;
        if (message.event === 'tick') {{ ticks.add(1); return; }}
        events.add(1);
        const order = openOrders.get(message.clientOrderId);
        // Each event must be the next one of its order: accepted, partial fills, filled.
        const expected = order === undefined ? null : order.seen === 0 ? 'accepted'
          : order.seen + 1 === CONFIG.eventsPerOrder ? 'filled' : 'partial_fill';
        if (!order || expected !== message.event) {{ eventBad.add(1); return; }}
        order.seen++;
        if (order.seen === 1) eventFirstMs.add(Date.now() - order.at);
        if (order.seen === CONFIG.eventsPerOrder) {{
          eventLastMs.add(Date.now() - order.at);
          openOrders.delete(message.clientOrderId);
        }}
        return;
      }}
      if (message.type !== 'ack') {{ unexpected.add(1); return; }}
      acks.add(1);
      if (!Number.isSafeInteger(message.seq) || message.seq < 1
          || message.n !== connectionBase + message.seq || message.n > nextN) {{
        unexpected.add(1); return;
      }}
      const item = pending.get(message.n);
      if (item !== undefined) {{
        clearTimeout(item.timer); pending.delete(message.n); ackMs.add(Date.now() - item.at);
      }}
      // A jump leaves a hole for every sequence it skipped. An ack that fills a hole
      // arrived out of order; one below the last sequence that fills nothing is a duplicate.
      if (message.seq > lastSeq) {{
        for (let s = lastSeq + 1; s < message.seq; s++) holes.add(s);
        lastSeq = message.seq;
      }} else if (holes.delete(message.seq)) {{
        reorderCount++;
      }} else {{
        duplicateCount++;
        return;
      }}
      if (item === undefined) unexpected.add(1);
    }};
    ws.onpong = () => {{
      if (lastPingAt < 0) return;
      pongs.add(1); pingMs.add(Date.now() - lastPingAt); lastPingAt = -1;
    }};
    ws.onping = () => {{ serverPings.add(1); }};
    ws.onclose = (event) => {{
      finishConnection(); opened = false;
      if (event.code === 1000) {{ clientCloses.add(1); finalize(); return; }}
      serverCloses.add(1);
      // Count a reconnect only once it really starts. Never leave k6 waiting for
      // a backoff that would finish outside this stage.
      if (attempts < CONFIG.maxReconnects
          && Date.now() + CONFIG.reconnectDelays[attempts] < deadline) {{
        attempts++;
        openDelay = setTimeout(open, CONFIG.reconnectDelays[attempts - 1]);
      }} else {{
        if (attempts >= CONFIG.maxReconnects) gaveUp.add(1);
        finalize();
      }}
    }};
  }};
  const openAt = startAt + (__VU - 1) * CONFIG.connectStaggerMs;
  openDelay = setTimeout(open, Math.max(0, openAt - Date.now()));
  finishTimer = setTimeout(() => {{
    if (ws !== null && ws.readyState === 1) ws.close(1000);
    else {{ finishConnection(); finalize(); }}
  }}, Math.max(0, deadline + CONFIG.drainMs - Date.now()));
}}
export function handleSummary(data) {{
  // A counter that never added a value is absent from the summary and means zero.
  const count = (name) => data.metrics[name]?.values?.count ?? 0;
  return {{'result.json': JSON.stringify({{engine: 'k6',
    ready: count('pts_ws_ready'), connect_failed: count('pts_ws_connect_failed'),
    reconnects: count('pts_ws_reconnect'), sent: count('pts_ws_sent'), acks: count('pts_ws_ack'),
    timeouts: count('pts_ws_ack_timeout'), pings: count('pts_ws_ping'), pongs: count('pts_ws_pong'),
    gaps: count('pts_ws_gap'), duplicates: count('pts_ws_duplicate'),
    reordered: count('pts_ws_reordered'),
    server_closes: count('pts_ws_close_server'), client_closes: count('pts_ws_close_client'),
    orders: count('pts_ws_order'), events: count('pts_ws_event'), ticks: count('pts_ws_tick'),
    bad_events: count('pts_ws_event_bad'), event_gaps: count('pts_ws_event_gap'),
    gave_up: count('pts_ws_gave_up'), server_pings: count('pts_ws_server_ping')}})}};
}}
"""
    return CompiledScript("script.js", source)


def validate_ws_summary(content: str, exit_code: int) -> dict | None:
    """The engine's own counts, or None when they are missing, malformed or not a clean exit."""
    return k6_summary(content, exit_code, _SUMMARY_KEYS)


@dataclass(frozen=True)
class WsStats:
    """Connection, heartbeat and loss counts observed by the client."""

    ready: int
    connect_failed: int
    reconnects: int
    acks: int
    timeouts: int
    pings: int
    pongs: int
    gaps: int
    duplicates: int
    reordered: int
    server_closes: int
    client_closes: int
    unexpected: int
    connect_ms: tuple[int, ...]
    ping_rtt_ms: tuple[int, ...]
    # Raw round trips of the messages that got their ack, in time order, in microseconds.
    ack_ms: tuple[int, ...]
    # Orders sent with a client order id, the order events and ticks received, events that
    # were not the next one of their order, and jumps in the per-connection event number.
    orders: int
    events: int
    ticks: int
    bad_events: int
    event_gaps: int
    # Raw send-to-first-event and send-to-last-event times of the orders, in microseconds.
    event_first_ms: tuple[int, ...]
    event_last_ms: tuple[int, ...]
    # Connections that ended for good because the server closed once more than the reconnect
    # limit allows, and the Ping frames the server sent.
    gave_up: int
    server_pings: int


@dataclass(frozen=True)
class WsRun:
    batches: tuple[MetricBatch, ...]
    metrics: Aggregate
    stats: WsStats
    incomplete: bool


def collect_ws_metrics(path: Path, recorder: Recorder, operation: str, *, summary: dict) -> WsRun:
    """Turn the engine's sample file into per-second schema v2 batches for WS messages.

    Each message is scheduled and sent when written and completed when its ack arrives or
    the ack timeout expires. Connection, heartbeat and loss counters are summed into the
    stats. The run is incomplete when samples are unreadable or disagree with the summary.
    """
    incomplete = False
    samples = []
    counters = dict.fromkeys(sorted(_STAT_METRICS | {"pts_ws_ack_timeout"}), 0)
    trends = {
        "connect_ms": [],
        "ping_rtt_ms": [],
        "ack_ms": [],
        "event_first_ms": [],
        "event_last_ms": [],
    }
    try:
        for at, metric, value, _ in samples_from(path, _SAMPLE_METRICS, trends=_TREND_METRICS):
            if metric == "pts_ws_sent" and value != 1:
                raise ValueError("METRIC_SAMPLE_INVALID")
            if value == 0 and (metric in _STAT_METRICS or metric == "pts_ws_ack_timeout"):
                continue
            samples.append((at, metric, value))
    except (OSError, ValueError):
        incomplete = True

    batches = []
    cutoff = None
    samples.sort(key=lambda sample: sample[0])
    for at, metric, value in samples:
        second = at.replace(microsecond=0)
        if cutoff is None:
            cutoff = second
        elif second > cutoff:
            batches.append(recorder.flush_before(second))
            cutoff = second
        if metric in _STAT_METRICS:
            counters[metric] += value
        elif metric in _TREND_METRICS:
            trends[_TREND_METRICS[metric]].append(int(round(value)))
        elif metric == "pts_ws_sent":
            recorder.record_scheduled(at, operation, protocol="ws", metric_kind="message")
            recorder.record_sent(at, operation, protocol="ws", metric_kind="message")
        elif metric == "pts_ws_ack_ms":
            trends["ack_ms"].append(int(round(value * 1000)))
            recorder.record_completed(
                at,
                operation,
                "success",
                int(round(value * 1000)),
                protocol="ws",
                metric_kind="message",
            )
        else:
            counters[metric] += value
            recorder.record_completed(
                at,
                operation,
                "timeout",
                ACK_TIMEOUT_MS * 1000,
                protocol="ws",
                metric_kind="message",
                count=value,
            )
    if cutoff is not None:
        batches.append(recorder.flush_before(cutoff + timedelta(seconds=1)))
    metrics = aggregate(batches)
    stats = WsStats(
        ready=counters["pts_ws_ready"],
        connect_failed=counters["pts_ws_connect_failed"],
        reconnects=counters["pts_ws_reconnect"],
        acks=counters["pts_ws_ack"],
        timeouts=counters["pts_ws_ack_timeout"],
        pings=counters["pts_ws_ping"],
        pongs=counters["pts_ws_pong"],
        gaps=counters["pts_ws_gap"],
        duplicates=counters["pts_ws_duplicate"],
        reordered=counters["pts_ws_reordered"],
        server_closes=counters["pts_ws_close_server"],
        client_closes=counters["pts_ws_close_client"],
        unexpected=counters["pts_ws_unexpected"],
        connect_ms=tuple(trends["connect_ms"]),
        ping_rtt_ms=tuple(trends["ping_rtt_ms"]),
        ack_ms=tuple(trends["ack_ms"]),
        orders=counters["pts_ws_order"],
        events=counters["pts_ws_event"],
        ticks=counters["pts_ws_tick"],
        bad_events=counters["pts_ws_event_bad"],
        event_gaps=counters["pts_ws_event_gap"],
        event_first_ms=tuple(trends["event_first_ms"]),
        event_last_ms=tuple(trends["event_last_ms"]),
        gave_up=counters["pts_ws_gave_up"],
        server_pings=counters["pts_ws_server_ping"],
    )
    # Every ack completes its message once, is a duplicate, or answers an unknown message.
    incomplete |= (
        metrics.sent != summary["sent"]
        or metrics.success + stats.duplicates + stats.unexpected != summary["acks"]
        or metrics.timeout != summary["timeouts"]
        or any(
            getattr(stats, name) != summary[name]
            for name in (
                "ready",
                "connect_failed",
                "reconnects",
                "acks",
                "timeouts",
                "pings",
                "pongs",
                "gaps",
                "duplicates",
                "reordered",
                "server_closes",
                "client_closes",
                "orders",
                "events",
                "ticks",
                "bad_events",
                "event_gaps",
                "gave_up",
                "server_pings",
            )
        )
    )
    if incomplete:
        metrics = mark_loss(batches)
    return WsRun(tuple(batches), metrics, stats, incomplete)


@dataclass(frozen=True)
class WsResult:
    status: str
    exit_code: int | None
    error: str | None
    wall_seconds: float
    # Engine process tree: CPU time and peak resident memory from the OS accounting.
    cpu_seconds: float
    max_rss_bytes: int
    run: WsRun | None


def run_ws(
    spec: WsSpec,
    executable,
    workdir,
    recorder: Recorder,
    *,
    cancel_event=None,
    ca_pem=None,
) -> WsResult:
    """Run one WS configuration with a dedicated Recorder; never reuse the directory."""
    workdir = Path(workdir).resolve()
    if workdir.exists():
        raise ValueError("RUN_DIRECTORY_EXISTS")
    executable = Path(executable).resolve()
    verify_engine("k6", executable)
    pem = authority_pem(spec.tls, ca_pem)
    workdir.mkdir(mode=0o700)
    extra_env = authority_env(workdir, pem)
    script = workdir / "script.js"
    script.write_text(compile_ws(spec).source)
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
    # The connection ramp, the stage, the ack drain, reconnect backoff and the close handshake.
    outcome = run_process(
        command,
        workdir,
        spec.duration_seconds + math.ceil(spec.ramp_seconds) + 40,
        cancel_event,
        discard_output=True,
        extra_env=extra_env,
    )
    if outcome.status != "EXITED":
        return WsResult(
            outcome.status if outcome.status in {"TIMED_OUT", "CANCELED"} else "FAILED",
            exit_code=outcome.returncode,
            error=outcome.status,
            wall_seconds=outcome.duration_seconds,
            cpu_seconds=outcome.cpu_seconds,
            max_rss_bytes=outcome.max_rss_bytes,
            run=None,
        )
    try:
        summary = validate_ws_summary(read_summary(workdir), outcome.returncode)
    except (OSError, UnicodeError):
        summary = None
    if summary is None:
        return WsResult(
            "FAILED",
            exit_code=outcome.returncode,
            error="SUMMARY_INVALID",
            wall_seconds=outcome.duration_seconds,
            cpu_seconds=outcome.cpu_seconds,
            max_rss_bytes=outcome.max_rss_bytes,
            run=None,
        )
    run = collect_ws_metrics(workdir / METRIC_FILE, recorder, spec.operation, summary=summary)
    return WsResult(
        "FAILED" if run.incomplete else "COMPLETED",
        exit_code=outcome.returncode,
        error="METRICS_INCOMPLETE" if run.incomplete else None,
        wall_seconds=outcome.duration_seconds,
        cpu_seconds=outcome.cpu_seconds,
        max_rss_bytes=outcome.max_rss_bytes,
        run=run,
    )


@dataclass(frozen=True)
class WsVerdict:
    verdict: str
    reason: str | None
    stats: WsStats
    steady_rps: float | None
    # The client's round trips against the Mock's distributed delays, when one was configured.
    delay: DelayCheck | None = None


def _valid_ws_counts(mock: dict) -> bool:
    return (
        valid_counts(mock.get("connections"), "accepted", "closed", "auth_failed", "server_closed")
        and valid_counts(mock.get("messages"), "client", "login", "subscribe", "invalid")
        and valid_counts(mock.get("acks"), "sent", "dropped", "duplicated", "reordered")
        and valid_counts(
            mock.get("heartbeat"), "client_pings", "pongs_sent", "server_pings", "pongs_received"
        )
        and valid_counts(
            mock.get("events"), "orders", "accepted", "partial_fill", "filled", "ticks"
        )
    )


def _valid_retries(retries, spec: WsSpec, count: int) -> bool:
    if not isinstance(retries, list) or len(retries) > spec.max_reconnects:
        return False
    previous = spec.connections
    for retry in retries:
        if (
            not valid_counts(retry, "count", "min_ms", "max_ms")
            or not 0 < retry["count"] <= previous
            or retry["min_ms"] > retry["max_ms"]
        ):
            return False
        previous = retry["count"]
    return sum(retry["count"] for retry in retries) == count


def _faults_observed(faults: WsFaults, mock: dict) -> bool:
    """Check what the per-connection fault schedule implies about the aggregate."""
    sessions = mock["connections"]["accepted"]
    closed = mock["connections"]["server_closed"]
    received = mock["messages"]["client"]
    acks = mock["acks"]
    if limit := faults.close_after:
        # A forced close consumes exactly limit messages. Only the other sessions
        # can have a partial sequence left.
        if not 0 <= received - closed * limit <= (sessions - closed) * (limit - 1):
            return False
    elif closed:
        return False
    if (
        (acks["dropped"] and not (faults.drop_every or faults.reorder_every))
        or (acks["duplicated"] and not faults.duplicate_every)
        or (acks["reordered"] and not faults.reorder_every)
    ):
        return False
    # The P10 sweeps isolate each ack fault. When several interact, the sums
    # alone do not identify which sequences overlapped on individual sessions.
    periods = (faults.drop_every, faults.duplicate_every, faults.reorder_every)
    if sum(bool(period) for period in periods) != 1:
        return True
    if faults.reorder_every == 1:
        # Hold the first, release it after the second, then start another pair.
        return received == 2 * acks["reordered"] + acks["dropped"]
    # For a single periodic fault, every session contributes full groups of N
    # plus at most N-1 trailing messages. A held final ack counts as dropped.
    period = max(periods)
    hits = acks["dropped"] + acks["duplicated"] + acks["reordered"]
    return 0 <= received - hits * period <= sessions * (period - 1)


def judge_ws(spec: WsSpec, run: WsRun, mock: dict | None, *, steady_rps: float | None) -> WsVerdict:
    """Decide the P10 local gate against the Mock's independent counts.

    The Mock's counts must agree with the client's; a disagreement is INCONCLUSIVE
    because neither side can be trusted more. Losses the faults are configured to cause
    must be observed exactly: every dropped ack becomes a client timeout, and every ack
    the Mock sent out of order must be seen filling a hole. A dropped ack is invisible to
    the client only when it is the last sequence number of its connection. When the server
    closes a connection, at most one message per connection can be in flight, plus one
    ack still held back by the reorder fault.
    """
    stats = run.stats

    def verdict(value, reason, delay=None):
        return WsVerdict(value, reason, stats, steady_rps, delay)

    def mismatch(truth, ours):
        return abs(truth - ours) > MAX_COUNT_ERROR * ours

    if run.incomplete or run.metrics.incomplete:
        return verdict(INCONCLUSIVE, "METRICS_INCOMPLETE")
    # A connection that used up its reconnects stops sending for good, so a run that
    # reached the limit has no steady window to check.
    exhausted = stats.gave_up > 0
    if steady_rps is not None and (
        type(steady_rps) not in (int, float) or not 0 <= steady_rps < math.inf
    ):
        return verdict(INCONCLUSIVE, "STEADY_RATE_INVALID")
    if steady_rps is None and not exhausted:
        return verdict(INCONCLUSIVE, "STEADY_WINDOW_TOO_SHORT")
    if not isinstance(mock, dict):
        return verdict(INCONCLUSIVE, "MOCK_TRUTH_MISSING")
    if not _valid_ws_counts(mock):
        return verdict(INCONCLUSIVE, "MOCK_COUNT_MISMATCH")
    reason = tls_truth_reason(spec.tls, mock, mock["connections"]["accepted"])
    if reason:
        return verdict(INCONCLUSIVE, reason)
    if spec.connect_rate_per_s:
        # Connections open one after another at the configured rate, so every second of the
        # ramp takes that many of them and the last second the remainder. Scheduling lets a
        # second vary by two connections or two percent of the rate, whichever is larger,
        # and may spill that many into an extra second. The Mock counts on its own clock.
        rate = spec.connect_rate_per_s
        connect = mock.get("connect")
        ramp = connect.get("ramp") if isinstance(connect, dict) else None
        if (
            not isinstance(ramp, list)
            or any(type(n) is not int or n < 0 for n in ramp)
            or sum(ramp) != mock["connections"]["accepted"]
        ):
            return verdict(INCONCLUSIVE, "MOCK_COUNT_MISMATCH")
        # Every second before the remainder takes the rate; the remainder and a possible
        # spillover are the last one or two seconds.
        expected = (spec.connections - 1) // rate + 1
        slack = max(2, rate // 50)
        remainder = spec.connections - (expected - 1) * rate
        if (
            not (len(ramp) == expected or (len(ramp) == expected + 1 and ramp[-1] <= slack))
            or any(abs(count - rate) > slack for count in ramp[: expected - 1])
            or abs(ramp[expected - 1] - remainder) > slack
        ):
            return verdict(FAIL, "CONNECT_RATE")
    closes = spec.faults.close_after > 0
    # A server close can lose one message in flight and one ack the reorder fault holds.
    lost_per_close = 1 + bool(spec.faults.reorder_every)
    in_flight_loss = mock["connections"]["server_closed"] * lost_per_close if closes else 0
    if (
        # Every accepted upgrade, reconnects included, ends in exactly one client open.
        mismatch(mock["connections"]["accepted"], stats.ready)
        or mismatch(mock["heartbeat"]["client_pings"], stats.pings)
        or mismatch(mock["heartbeat"]["pongs_sent"], stats.pongs)
        or mismatch(mock["acks"]["sent"], stats.acks)
        or mismatch(mock["acks"]["reordered"], stats.reordered)
        or not 0 <= run.metrics.sent - mock["messages"]["client"] <= in_flight_loss
    ):
        return verdict(INCONCLUSIVE, "MOCK_COUNT_MISMATCH")
    if stats.unexpected:
        return verdict(FAIL, "UNEXPECTED_MESSAGE")
    if closes:
        # Only the close fault may lose messages, and only one per server close. Every
        # server close is reconnected from, or ends its connection for good once the
        # reconnect limit is used up, and no connection reconnects more often than that.
        if (
            stats.server_closes != mock["connections"]["server_closed"]
            or stats.reconnects + stats.gave_up != stats.server_closes
            or stats.reconnects > spec.max_reconnects * spec.connections
            or stats.gave_up > spec.connections
            or (stats.gave_up and stats.reconnects < spec.max_reconnects * stats.gave_up)
            or stats.gaps
            or stats.duplicates
            or stats.timeouts > stats.server_closes * lost_per_close
        ):
            return verdict(FAIL, "FAULT_COUNT_MISMATCH")
        retries = mock.get("retries", [])
        # The Mock timed every reconnect from its own close to the login that followed. Each
        # retry number waits its configured delay, plus the close frame, the handshake and
        # the client's timer; a reconnect the Mock did not time cannot be checked.
        if not _valid_retries(retries, spec, stats.reconnects):
            return verdict(INCONCLUSIVE, "MOCK_COUNT_MISMATCH")
        for index, delay in enumerate(spec.reconnect_delays[: len(retries)]):
            truth = retries[index]
            overhead = max(RECONNECT_OVERHEAD_MS[0], RECONNECT_OVERHEAD_MS[1] * delay)
            if truth["min_ms"] < delay or truth["max_ms"] > delay + overhead:
                return verdict(FAIL, "RECONNECT_DELAY")
    else:
        if not spec.faults.drop_every and stats.gaps:
            return verdict(FAIL, "GAPS_DETECTED")
        if not spec.faults.duplicate_every and stats.duplicates:
            return verdict(FAIL, "DUPLICATES_DETECTED")
        if stats.server_closes or stats.reconnects or stats.gave_up:
            return verdict(FAIL, "UNEXPECTED_CLOSE")
        if (
            spec.faults.drop_every
            and not 0 <= mock["acks"]["dropped"] - stats.gaps <= spec.connections
        ):
            return verdict(FAIL, "FAULT_COUNT_MISMATCH")
        if spec.faults.duplicate_every and stats.duplicates != mock["acks"]["duplicated"]:
            return verdict(FAIL, "FAULT_COUNT_MISMATCH")
        if spec.faults.drop_every and stats.timeouts != mock["acks"]["dropped"]:
            return verdict(FAIL, "FAULT_COUNT_MISMATCH")
        if not spec.faults.drop_every and stats.timeouts:
            return verdict(FAIL, "ACK_TIMEOUT")
        if not spec.faults.reorder_every and stats.reordered:
            return verdict(FAIL, "UNEXPECTED_REORDER")
    if stats.connect_failed or mock["connections"]["auth_failed"]:
        return verdict(FAIL, "CONNECT_FAILED")
    if stats.ready != spec.connections + stats.reconnects:
        return verdict(FAIL, "CONNECTION_TARGET")
    if not _faults_observed(spec.faults, mock):
        return verdict(FAIL, "FAULT_COUNT_MISMATCH")
    if (
        stats.ready != stats.server_closes + stats.client_closes
        or mock["connections"]["closed"] != mock["connections"]["accepted"]
        or mock["messages"]["login"] != stats.ready
        or mock["messages"]["subscribe"] != stats.ready
        or mock["messages"]["invalid"]
        or run.metrics.sent != run.metrics.completed
    ):
        return verdict(INCONCLUSIVE, "MOCK_COUNT_MISMATCH")
    # The Mock pushes the configured events for every order it received and a tick per
    # interval. Only a server close can lose them: the order still in flight and the
    # events the closed connection had not delivered, at most one tick per connection end.
    truth = mock["events"]
    pushed = truth["accepted"] + truth["partial_fill"] + truth["filled"]
    per_order = spec.faults.events_per_order
    closed = mock["connections"]["server_closed"] if closes else 0
    if (
        stats.orders != (run.metrics.sent if per_order else 0)
        or truth["accepted"] != (truth["orders"] if per_order else 0)
        or truth["filled"] != (truth["orders"] if per_order > 1 else 0)
        or pushed != truth["orders"] * per_order
        or not 0 <= stats.orders - truth["orders"] <= closed
        or not 0 <= pushed - stats.events <= closed * per_order
        or not 0 <= truth["ticks"] - stats.ticks <= mock["connections"]["accepted"]
    ):
        return verdict(INCONCLUSIVE, "MOCK_COUNT_MISMATCH")
    if stats.bad_events or stats.event_gaps:
        return verdict(FAIL, "EVENT_MISMATCH")
    if not spec.faults.push_every_ms and stats.ticks:
        return verdict(FAIL, "UNEXPECTED_EVENT")
    if (
        not closes
        and per_order
        and (len(stats.event_first_ms) != stats.orders or len(stats.event_last_ms) != stats.orders)
    ):
        return verdict(INCONCLUSIVE, "METRICS_INCOMPLETE")
    if (
        not closes
        and 0 < spec.faults.push_every_ms < spec.duration_seconds * 1000
        and not stats.ticks
    ):
        return verdict(FAIL, "EVENT_MISMATCH")
    # A duplicated ack is a second copy of a message the client already measured once.
    delay = None
    if spec.faults.delay_ms:
        expected_acks = mock["acks"]["sent"] - mock["acks"]["duplicated"]
        if (
            not valid_delays(mock.get("delays"), expected_acks)
            or len(stats.ack_ms) != expected_acks
        ):
            return verdict(INCONCLUSIVE, "MOCK_COUNT_MISMATCH")
        if spec.faults.delay_dist:
            # Every delayed message was measured: its ack completed it or was unexpected.
            delay = check_delays(stats.ack_ms, mock["delays"])
            if not delay.ok:
                return verdict(FAIL, "DELAY_NOT_OBSERVED", delay)
        elif sorted(stats.ack_ms)[len(stats.ack_ms) // 2] < spec.faults.delay_ms * 1000:
            return verdict(FAIL, "DELAY_NOT_OBSERVED")
    if stats.pings != stats.pongs:
        return verdict(FAIL, "HEARTBEAT_LOST", delay)
    heartbeat = mock["heartbeat"]
    if not spec.faults.server_ping_every_ms and (heartbeat["server_pings"] or stats.server_pings):
        return verdict(FAIL, "UNEXPECTED_PING", delay)
    if (
        not closes
        and 0 < spec.faults.server_ping_every_ms < spec.duration_seconds * 1000
        and not stats.server_pings
    ):
        return verdict(FAIL, "HEARTBEAT_LOST", delay)
    # A Ping written just before its connection ended is neither received nor answered;
    # every other one must be both.
    ended = mock["connections"]["accepted"]
    if (
        not 0 <= heartbeat["server_pings"] - stats.server_pings <= ended
        or not 0 <= heartbeat["server_pings"] - heartbeat["pongs_received"] <= ended
    ):
        return verdict(FAIL, "HEARTBEAT_LOST", delay)
    if not exhausted and abs(steady_rps - spec.rate_msg_s) > MAX_DEVIATION * spec.rate_msg_s:
        return verdict(FAIL, "RATE_DEVIATION", delay)
    return verdict(PASS, None, delay)
