"""Run the P10 local gate: fixed connections and message rates against a fresh loopback WS Mock."""

import json
import math
import os
import platform
import sys
import uuid
from urllib.request import Request

from engine_gate import HOST, K6, K6_TLS, ROOT, mock_counts, mock_session, tls_engine_note
from pts_platform.engines.load import MIN_STEADY_SECONDS, steady_window
from pts_platform.engines.ws import WsFaults, WsSpec, judge_ws, run_ws
from pts_platform.metrics import Recorder

# Every configuration stays inside L04 (100–1000 WS, 100–1000 msg/s). The two fixed runs
# take one point each; the sweeps vary one dimension at a time; the fault runs take one
# fault each. 45 s covers two heartbeats, 30 s covers one.
CONFIGS = (
    ("fixed", "fixed-100", dict(connections=100, rate_msg_s=100, duration_seconds=45), WsFaults()),
    (
        "fixed",
        "fixed-1000",
        dict(connections=1000, rate_msg_s=1000, duration_seconds=45),
        WsFaults(),
    ),
    (
        "rate-sweep",
        "rate-100",
        dict(connections=200, rate_msg_s=100, duration_seconds=30),
        WsFaults(),
    ),
    (
        "rate-sweep",
        "rate-500",
        dict(connections=200, rate_msg_s=500, duration_seconds=30),
        WsFaults(),
    ),
    (
        "rate-sweep",
        "rate-1000",
        dict(connections=200, rate_msg_s=1000, duration_seconds=30),
        WsFaults(),
    ),
    (
        "connection-sweep",
        "conn-100",
        dict(connections=100, rate_msg_s=500, duration_seconds=30),
        WsFaults(),
    ),
    (
        "connection-sweep",
        "conn-500",
        dict(connections=500, rate_msg_s=500, duration_seconds=30),
        WsFaults(),
    ),
    (
        "connection-sweep",
        "conn-1000",
        dict(connections=1000, rate_msg_s=500, duration_seconds=30),
        WsFaults(),
    ),
    # 20 connections at 50 msg/s give each about 50 messages in 20 s: five dropped and five
    # duplicated per connection, and one server close after 30 messages, with time to reconnect.
    (
        "fault",
        "drop",
        dict(connections=20, rate_msg_s=50, duration_seconds=20),
        WsFaults(drop_every=10),
    ),
    (
        "fault",
        "duplicate",
        dict(connections=20, rate_msg_s=50, duration_seconds=20),
        WsFaults(duplicate_every=10),
    ),
    (
        "fault",
        "close",
        dict(connections=20, rate_msg_s=50, duration_seconds=20),
        WsFaults(close_after=30),
    ),
    # Every fifth ack waits for the next message of its connection. 20 connections at
    # 200 msg/s leave 100 ms between two messages, far below the 2 s ack timeout.
    (
        "reorder",
        "reorder",
        dict(connections=20, rate_msg_s=200, duration_seconds=20),
        WsFaults(reorder_every=5),
    ),
    # 100 connections at 100 msg/s leave a second between two messages of one connection,
    # far above the 100 ms mean ack delay, so a delayed ack never holds up the next one.
    (
        "delay",
        "delay-exp-100",
        dict(connections=100, rate_msg_s=100, duration_seconds=20),
        WsFaults(delay_ms=100, delay_dist="exponential", seed=7),
    ),
    # Every message is an order answered by three pushed events: 100 connections at
    # 200 msg/s send 200 orders per second and receive 600 events per second.
    (
        "push",
        "order-events",
        dict(connections=100, rate_msg_s=200, duration_seconds=20),
        WsFaults(events_per_order=3),
    ),
    # Every subscribed connection receives a tick every 100 ms, without sending for it:
    # 200 connections add 2000 pushed messages per second to the 100 sent per second.
    (
        "push",
        "ticks",
        dict(connections=200, rate_msg_s=100, duration_seconds=20),
        WsFaults(push_every_ms=100),
    ),
    # Connections open at a fixed rate instead of all at once, then keep the load: 1000
    # connections at 100 per second take 10 s to open, like the fixed-1000 run otherwise.
    (
        "connect",
        "connect-100",
        dict(connections=1000, rate_msg_s=1000, duration_seconds=30, connect_rate_per_s=100),
        WsFaults(),
    ),
    # 200 connections at 20 per second also take 10 s to open.
    (
        "connect",
        "connect-20",
        dict(connections=200, rate_msg_s=100, duration_seconds=20, connect_rate_per_s=20),
        WsFaults(),
    ),
    # The server closes every connection after three messages. With two reconnects allowed,
    # each connection is closed three times, reconnects twice and then gives up; at 2.5
    # messages per second and connection that takes about four seconds.
    (
        "reconnect",
        "reconnect-limit",
        dict(connections=20, rate_msg_s=50, duration_seconds=10, max_reconnects=2),
        WsFaults(close_after=3),
    ),
    # The same closes with backoff: the reconnects of one connection wait 250 ms, 500 ms
    # and 1000 ms in turn, and the Mock times each from its own close to the next login.
    (
        "reconnect",
        "reconnect-backoff",
        dict(
            connections=20,
            rate_msg_s=50,
            duration_seconds=20,
            max_reconnects=3,
            reconnect_delay_ms=250,
            reconnect_max_delay_ms=2000,
        ),
        WsFaults(close_after=3),
    ),
    # The server pings every logged-in connection every five seconds: four per connection
    # in 20 seconds, answered by the client without any script action.
    (
        "heartbeat",
        "server-heartbeat",
        dict(connections=100, rate_msg_s=100, duration_seconds=20),
        WsFaults(server_ping_every_ms=5000),
    ),
)
# The same fixed run over wss, against a Mock started with -tls: k6 verifies the Mock's
# throwaway certificate against the authority it announced, and the Mock counts the
# handshakes and the negotiated versions.
TLS_CONFIGS = (
    ("tls", "tls-100", dict(connections=100, rate_msg_s=100, duration_seconds=20), WsFaults()),
)
# A comma-separated argument selects groups, so one sweep can be repeated on its own.
if len(sys.argv) > 1:
    groups = set(sys.argv[1].split(","))
    unknown = groups - {group for group, *_ in (*CONFIGS, *TLS_CONFIGS)}
    if unknown:
        raise SystemExit("UNKNOWN_GROUP " + ",".join(sorted(unknown)))
    CONFIGS = tuple(config for config in CONFIGS if config[0] in groups)
    TLS_CONFIGS = tuple(config for config in TLS_CONFIGS if config[0] in groups)
WARMUP_SECONDS = 5

run_root = ROOT / ".local/poc" / ("ws-p10-" + uuid.uuid4().hex)
TLS_ENGINE_NOTE = tls_engine_note() if TLS_CONFIGS else None
run_root.mkdir(parents=True, mode=0o700)
records = []


def run_config(config, origin, opener, ca_pem):
    group, name, settings, faults = config
    engine = K6_TLS if ca_pem else K6
    namespace = "ws-" + uuid.uuid4().hex[:12]
    body = json.dumps(faults.model_dump()).encode()
    request = Request(
        origin + "/__admin/config?namespace=" + namespace,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with opener.open(request, timeout=2) as response:
        if response.status != 200:
            raise RuntimeError("MOCK_CONFIG_REJECTED")
    spec = WsSpec(
        url=origin.replace("https://", "wss://").replace("http://", "ws://")
        + f"/v1/ws?namespace={namespace}",
        namespace=namespace,
        faults=faults,
        **settings,
    )
    recorder = Recorder(
        project_id="p", run_id="p10-local", workload_id=name, shard_id="s", attempt=1
    )
    result = run_ws(spec, engine, run_root / f"k6-{name}", recorder, ca_pem=ca_pem)
    if result.run is None:
        raise RuntimeError(f"WS_ENGINE_FAILED {name}: {result.status} {result.error}")
    truth = mock_counts(opener, origin, namespace, websocket=True)
    # The steady window starts once every connection is open and has warmed up.
    warmup = WARMUP_SECONDS + math.ceil(spec.ramp_seconds)
    window = steady_window(result.run.batches, warmup_seconds=warmup)
    steady_rps = window.rps if window.seconds >= MIN_STEADY_SECONDS else None
    verdict = judge_ws(spec, result.run, truth, steady_rps=steady_rps)
    rtts = sorted(result.run.stats.ping_rtt_ms)
    stats = result.run.stats

    def percentile(values, share):
        """The nearest-rank value of whole-millisecond client timestamps, or None."""
        if not values:
            return None
        return sorted(values)[-(-share * len(values) // 100) - 1]

    record = {
        "group": group,
        "tls": spec.tls,
        "config": name,
        **settings,
        "faults": faults.model_dump(),
        "ramp_seconds": spec.ramp_seconds,
        "connect_ramp": truth["connect"]["ramp"],
        "reconnect_delays_ms": list(spec.reconnect_delays),
        "engine_status": result.status,
        "engine_exit_code": result.exit_code,
        "wall_seconds": round(result.wall_seconds, 3),
        "engine_cpu_seconds": round(result.cpu_seconds, 3),
        "engine_max_rss_bytes": result.max_rss_bytes,
        "verdict": verdict.verdict,
        "reason": verdict.reason,
        "steady_rps": None if steady_rps is None else round(steady_rps, 4),
        "steady_seconds": window.seconds,
        "client": {
            "ready": stats.ready,
            "connect_failed": stats.connect_failed,
            "reconnects": stats.reconnects,
            "sent": result.run.metrics.sent,
            "acks": stats.acks,
            "timeouts": stats.timeouts,
            "pings": stats.pings,
            "pongs": stats.pongs,
            "gaps": stats.gaps,
            "duplicates": stats.duplicates,
            "reordered": stats.reordered,
            "server_closes": stats.server_closes,
            "client_closes": stats.client_closes,
            "unexpected": stats.unexpected,
            "orders": stats.orders,
            "events": stats.events,
            "ticks": stats.ticks,
            "bad_events": stats.bad_events,
            "event_gaps": stats.event_gaps,
            "gave_up": stats.gave_up,
            "server_pings": stats.server_pings,
            "event_first_ms_p50": percentile(stats.event_first_ms, 50),
            "event_last_ms_p50": percentile(stats.event_last_ms, 50),
            "event_last_ms_max": max(stats.event_last_ms, default=None),
            "connect_ms_max": max(stats.connect_ms, default=None),
            "ping_rtt_ms_p50": rtts[-(-50 * len(rtts) // 100) - 1] if rtts else None,
            "ping_rtt_ms_p95": rtts[-(-95 * len(rtts) // 100) - 1] if rtts else None,
            "ping_rtt_ms_max": rtts[-1] if rtts else None,
        },
        "mock_truth": truth,
        "delay": None if verdict.delay is None else verdict.delay.report(),
        "incomplete": result.run.incomplete,
    }
    client = record["client"]
    print(
        f"{name}: {verdict.verdict} {verdict.reason or ''} "
        f"steady {steady_rps and round(steady_rps, 2)} msg/s, "
        f"ready {client['ready']}, sent {client['sent']}, acks {client['acks']}, "
        f"gaps {client['gaps']}, duplicates {client['duplicates']}, "
        f"reordered {client['reordered']}, "
        f"timeouts {client['timeouts']}, server closes {client['server_closes']}, "
        f"pings {client['pings']}/pongs {client['pongs']}, "
        f"cpu {result.cpu_seconds:.2f}s, rss {result.max_rss_bytes} B"
        + (f", {verdict.delay.summary()}" if verdict.delay else "")
        + (f", tls {truth['tls']}" if spec.tls else "")
        + (
            f", orders {client['orders']}, events {client['events']}, "
            f"ticks {client['ticks']}, bad {client['bad_events']}, "
            f"gaps {client['event_gaps']}, "
            f"mock events {truth['events']}"
            if group == "push"
            else ""
        )
        + (f", connect ramp {truth['connect']['ramp']}" if group == "connect" else "")
        + (
            f", gave up {client['gave_up']}, "
            f"server pings {client['server_pings']}/{truth['heartbeat']['server_pings']}, "
            f"mock pongs {truth['heartbeat']['pongs_received']}"
            if group in {"reconnect", "heartbeat"}
            else ""
        )
        + (f", retries {truth.get('retries')}" if group == "reconnect" else ""),
        flush=True,
    )
    return record


for secure, configs in ((False, CONFIGS), (True, TLS_CONFIGS)):
    if not configs:
        continue
    with mock_session(run_root, "mock-ws", secure=secure) as session:
        for config in configs:
            records.append(run_config(config, *session))

passed = all(record["verdict"] == "PASS" for record in records)
report = {
    "profile": f"{HOST}-local-p10",
    "platform": f"{platform.system()}-{platform.machine()}",
    "python": platform.python_version(),
    "cpu_count": os.cpu_count(),
    "engine": "k6 2.4.0",
    "records": records,
    "passed": passed,
    "tls_engine": TLS_ENGINE_NOTE,
    "limitations": [
        "loopback Go Mock only; no capacity claim for this machine",
        "the TLS group uses the Mock's throwaway authority",
        "pushes follow the ack decision at once; no push delay, loss or reordering",
        "process peak RSS only, no FD or per-connection memory sampling",
    ],
}
(run_root / "report.json").write_text(json.dumps(report, indent=2) + "\n")
print("REPORT=" + str(run_root / "report.json"))
if not passed:
    raise SystemExit("P10_LOCAL_GATE_FAILED")
