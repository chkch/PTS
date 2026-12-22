"""WS connections and message control: compilation, per-second metrics and verdicts."""

import json
import re
from datetime import UTC, datetime, timedelta

import pytest
from pts_platform.engines.ws import (
    FAIL,
    INCONCLUSIVE,
    PASS,
    WsFaults,
    WsSpec,
    collect_ws_metrics,
    compile_ws,
    judge_ws,
)
from pts_platform.metrics import Recorder

T0 = datetime(2026, 1, 1, tzinfo=UTC)
URL = "ws://127.0.0.1:19001/v1/ws?namespace=ws-1"


def spec(**changes):
    return WsSpec(
        **(
            dict(url=URL, namespace="ws-1", connections=1, rate_msg_s=100, duration_seconds=45)
            | changes
        )
    )


def point(metric, second, value, tags=None, offset_ms=100):
    at = T0 + timedelta(seconds=second, milliseconds=offset_ms)
    return {
        "type": "Point",
        "metric": metric,
        "data": {"time": at.isoformat(), "value": value, "tags": tags or {}},
    }


def lines(*points):
    # The engine only emits a counter point when it adds a non-zero value.
    emitted = [item for item in points if item["data"]["value"] != 0]
    return "".join(json.dumps(item) + "\n" for item in emitted)


def heartbeat(second=1, rtt=1):
    return (
        point("pts_ws_ping", second, 1, offset_ms=890),
        point("pts_ws_pong", second, 1, offset_ms=900),
        point("pts_ws_ping_ms", second, rtt, offset_ms=900),
    )


def summary(**changes):
    return {
        "engine": "k6",
        "ready": 1,
        "connect_failed": 0,
        "reconnects": 0,
        "sent": 2,
        "acks": 2,
        "timeouts": 0,
        "pings": 1,
        "pongs": 1,
        "gaps": 0,
        "duplicates": 0,
        "reordered": 0,
        "server_closes": 0,
        "client_closes": 1,
        "orders": 0,
        "events": 0,
        "ticks": 0,
        "bad_events": 0,
        "event_gaps": 0,
        "gave_up": 0,
        "server_pings": 0,
    } | changes


def mock(**changes):
    """Mock counts; a nested change replaces its keys and keeps the other defaults."""
    # A complete fixture has one login, subscription and close per accepted connection.
    count = changes.get("connections", {}).get("accepted", 1)
    base = {
        "connections": {"accepted": count, "closed": count, "auth_failed": 0, "server_closed": 0},
        "messages": {
            "received": 2 + 2 * count,
            "login": count,
            "subscribe": count,
            "client": 2,
            "invalid": 0,
        },
        "acks": {"sent": 2, "dropped": 0, "duplicated": 0, "reordered": 0},
        "heartbeat": {"client_pings": 1, "pongs_sent": 1, "server_pings": 0, "pongs_received": 0},
        "events": {"orders": 0, "accepted": 0, "partial_fill": 0, "filled": 0, "ticks": 0},
        "connect": {"first_ms": 0, "last_ms": 0, "ramp": []},
        "retries": [],
    }
    for key, value in changes.items():
        base[key] = base[key] | value if isinstance(value, dict) else value
    return base


def collect(tmp_path, content, engine_summary):
    path = tmp_path / "telemetry.jsonl"
    path.write_text(content)
    recorder = Recorder(project_id="p", run_id="r", workload_id="w", shard_id="s", attempt=1)
    return collect_ws_metrics(path, recorder, "ws_echo", summary=engine_summary)


def clean_points():
    return (
        point("pts_ws_sent", 0, 1),
        point("pts_ws_ack", 0, 1, offset_ms=110),
        point("pts_ws_ack_ms", 0, 2, offset_ms=110),
        point("pts_ws_sent", 1, 1),
        point("pts_ws_ack", 1, 1, offset_ms=110),
        point("pts_ws_ack_ms", 1, 2, offset_ms=110),
        point("pts_ws_ready", 0, 1, offset_ms=50),
        *heartbeat(),
        point("pts_ws_close_client", 2, 1, offset_ms=2200),
    )


def clean_content():
    return lines(*clean_points())


def test_compile_gives_every_vu_one_connection_with_heartbeat_and_gap_tracking():
    source = compile_ws(spec(connections=1000, rate_msg_s=1000, jitter_seconds=1)).source
    assert re.search(r"vus:1000,\s*iterations:1", source)
    assert source.count("executor:") == 1
    for name in (
        "pts_ws_ready",
        "pts_ws_sent",
        "pts_ws_ack",
        "pts_ws_ack_ms",
        "pts_ws_ack_timeout",
        "pts_ws_ping",
        "pts_ws_pong",
        "pts_ws_ping_ms",
        "pts_ws_gap",
        "pts_ws_duplicate",
        "pts_ws_reordered",
        "pts_ws_reconnect",
        "pts_ws_close_client",
        "pts_ws_close_server",
    ):
        assert f"'{name}'" in source
    # A jump leaves holes that a late ack fills as a reorder instead of a duplicate.
    assert "holes.delete(message.seq)" in source and "reorderCount++" in source
    assert '"heartbeatMs": 20000' in source and '"jitterMs": 1000' in source
    assert '"intervalMs": 1000.0,' in source
    assert "new WebSocket(" in source and "k6/websockets" in source
    assert '"url": "ws://127.0.0.1:19001/v1/ws?namespace=ws-1"' in source
    assert "__" not in source.replace("__VU", "")


@pytest.mark.parametrize(
    "changes",
    [
        {"connections": 0},
        {"connections": 1001},
        {"connections": 10.0},
        {"rate_msg_s": 0},
        {"rate_msg_s": 1001},
        {"duration_seconds": 4},
        {"duration_seconds": 121},
        {"heartbeat_seconds": 0},
        {"heartbeat_seconds": 31},
        {"jitter_seconds": 6},
        {"jitter_seconds": 20},
        {"namespace": "other"},
        {"namespace": "Bad"},
        {"url": "ws://example.com/v1/ws?namespace=ws-1"},
        {"url": "ws://127.0.0.1:22/v1/ws?namespace=ws-1"},
        {"url": "ws://127.0.0.1:19001/v1/ws?namespace=ws-1&token=x"},
        {"faults": {"drop_every": -1}},
        {"faults": {"close_after": 0.5}},
        {"faults": {"reorder_every": -1}},
        {"faults": {"delay_dist": "exponential"}},
        {"faults": {"delay_ms": 5, "delay_dist": "normal"}},
        {"faults": {"seed": -1}},
        {"faults": {"events_per_order": -1}},
        {"faults": {"events_per_order": 101}},
        {"faults": {"push_every_ms": 9}},
        {"faults": {"push_every_ms": 60001}},
        {"faults": {"server_ping_every_ms": 9}},
        {"connect_rate_per_s": -1},
        {"connect_rate_per_s": 1001},
        {"reconnect_delay_ms": 10},
        {"reconnect_delay_ms": 60001},
        # The cap cannot be below the first delay.
        {"reconnect_max_delay_ms": 100},
        # The ramp and the duration together must fit the longest run.
        {"connections": 100, "duration_seconds": 111, "connect_rate_per_s": 10},
        {"max_reconnects": 4},
        {"operation": "1 ws"},
    ],
)
def test_ws_spec_rejects_unsafe_or_unsupported_configuration(changes):
    with pytest.raises(ValueError):
        spec(**changes)


def test_connect_rate_spaces_the_connections_and_lengthens_the_run():
    paced = spec(connections=100, duration_seconds=20, connect_rate_per_s=100)
    # 100 connections at 100 per second: the last one opens 0.99 s after the first.
    assert paced.ramp_seconds == 0.99
    assert spec().ramp_seconds == 0.0
    source = compile_ws(paced).source
    assert '"connectStaggerMs": 10.0, "rampMs": 990.0' in source
    assert "maxDuration:'51s'" in source
    # A VU that starts late still uses the same clock as every other VU.
    assert "exec.scenario.startTime" in source
    assert "const openAt = startAt + (__VU - 1) * CONFIG.connectStaggerMs" in source
    assert "setTimeout(open, Math.max(0, openAt - Date.now()))" in source
    # The stage and the final close both start after the ramp.
    assert "const deadline = startAt + CONFIG.rampMs + CONFIG.durationMs" in source
    assert "}, Math.max(0, deadline + CONFIG.drainMs - Date.now()))" in source
    assert '"connectStaggerMs": 0, "rampMs": 0.0' in compile_ws(spec()).source


def ramp_judge(tmp_path, ramp, accepted=None, **settings):
    """Judge a run in which the client opened one connection per entry of the Mock's ramp.

    `accepted` overrides how many connections the Mock says it accepted.
    """
    opened = sum(ramp)
    content = lines(
        *(
            item
            for item in clean_points()
            if item["metric"] not in {"pts_ws_ready", "pts_ws_close_client"}
        ),
        point("pts_ws_close_client", 2, opened),
        *(point("pts_ws_ready", 0, 1, offset_ms=50 + i) for i in range(opened)),
    )
    return judge(
        tmp_path,
        content=content,
        engine_summary=summary(ready=opened, client_closes=opened),
        truth=mock(
            connections={"accepted": opened if accepted is None else accepted},
            connect={"ramp": ramp},
        ),
        configured=spec(**settings),
    )


def test_connect_rate_is_judged_from_the_mock_clock(tmp_path):
    paced = dict(duration_seconds=20, connect_rate_per_s=100)
    # All 100 connections fall in the first second of the ramp, or all but two of them
    # with the rest spilling into the next second.
    for ramp in ([100], [98, 2]):
        verdict = ramp_judge(tmp_path, ramp, connections=100, **paced)
        assert (verdict.verdict, verdict.reason) == (PASS, None), ramp
    # A second clearly off the rate, or a large spillover, means the connections did not
    # open at the configured pace.
    for ramp in ([60, 40], [97, 2, 1], [97, 3]):
        verdict = ramp_judge(tmp_path, ramp, connections=100, **paced)
        assert (verdict.verdict, verdict.reason) == (FAIL, "CONNECT_RATE"), ramp
    # The Mock's ramp must account for every connection it accepted.
    verdict = ramp_judge(tmp_path, [99], accepted=100, connections=100, **paced)
    assert (verdict.verdict, verdict.reason) == (INCONCLUSIVE, "MOCK_COUNT_MISMATCH")
    # A rate below the connection count spreads them over several seconds, each of which
    # takes the rate within the same slack; the last takes the remainder.
    slower = dict(connections=250, connect_rate_per_s=100, duration_seconds=20)
    for ramp in ([100, 100, 50], [98, 102, 50], [100, 100, 48, 2]):
        verdict = ramp_judge(tmp_path, ramp, **slower)
        assert (verdict.verdict, verdict.reason) == (PASS, None), ramp
    for ramp in ([100, 50, 100], [100, 103, 47], [100, 100, 47, 3], [98, 98, 54]):
        verdict = ramp_judge(tmp_path, ramp, **slower)
        assert (verdict.verdict, verdict.reason) == (FAIL, "CONNECT_RATE"), ramp


def test_compile_tells_the_client_how_many_events_an_order_gets():
    source = compile_ws(spec(faults=WsFaults(events_per_order=3))).source
    assert '"eventsPerOrder": 3' in source
    # The order id is built from the message number, so pushed events find their order.
    assert "message.clientOrderId = 'o-' + id" in source
    assert "if (CONFIG.eventsPerOrder > 0) {" in source
    assert '"eventsPerOrder": 0' in compile_ws(spec()).source


def order_points():
    """Two orders answered by three events each, ten ticks, one bad event and one gap."""
    return (
        point("pts_ws_order", 0, 2),
        point("pts_ws_event", 0, 6),
        point("pts_ws_event_first_ms", 0, 1, offset_ms=120),
        point("pts_ws_event_first_ms", 1, 2, offset_ms=120),
        point("pts_ws_event_last_ms", 0, 3, offset_ms=130),
        point("pts_ws_event_last_ms", 1, 4, offset_ms=130),
        point("pts_ws_tick", 2, 10),
        point("pts_ws_event_bad", 2, 1),
        point("pts_ws_event_gap", 2, 1),
    )


ORDER_SUMMARY = dict(orders=2, events=6, ticks=10, bad_events=1, event_gaps=1)
ORDER_TRUTH = {"events": {"orders": 2, "accepted": 2, "partial_fill": 2, "filled": 2, "ticks": 10}}


def test_order_events_and_ticks_are_summed_into_the_stats(tmp_path):
    content = lines(*clean_points(), *order_points())
    run = collect(tmp_path, content, summary(**ORDER_SUMMARY))
    assert run.incomplete is False
    assert (run.stats.orders, run.stats.events, run.stats.ticks) == (2, 6, 10)
    assert (run.stats.bad_events, run.stats.event_gaps) == (1, 1)
    # The raw send-to-event times, in whole milliseconds like every client timestamp.
    assert (run.stats.event_first_ms, run.stats.event_last_ms) == ((1, 2), (3, 4))
    assert collect(tmp_path, content, summary(events=5)).incomplete is True


def test_order_events_and_ticks_must_match_the_mock(tmp_path):
    configured = spec(faults=WsFaults(events_per_order=3, push_every_ms=100))
    clean = [
        item
        for item in order_points()
        if "bad" not in item["metric"] and "gap" not in item["metric"]
    ]
    passing = dict(ORDER_SUMMARY, bad_events=0, event_gaps=0)
    verdict = judge(
        tmp_path,
        content=lines(*clean_points(), *clean),
        engine_summary=summary(**passing),
        truth=mock(**ORDER_TRUTH),
        configured=configured,
    )
    assert (verdict.verdict, verdict.reason) == (PASS, None)
    # An event out of place, or a jump in the event number, is a loss or a misdelivery.
    for points, changes in (
        (order_points(), ORDER_SUMMARY),
        (
            (
                point("pts_ws_order", 0, 2),
                point("pts_ws_event", 0, 6),
                point("pts_ws_tick", 2, 10),
                point("pts_ws_event_gap", 1, 1),
            ),
            dict(ORDER_SUMMARY, bad_events=0),
        ),
    ):
        verdict = judge(
            tmp_path,
            content=lines(*clean_points(), *points),
            engine_summary=summary(**changes),
            truth=mock(**ORDER_TRUTH),
            configured=configured,
        )
        assert (verdict.verdict, verdict.reason) == (FAIL, "EVENT_MISMATCH")
    # The Mock's events must be its orders times the configured count, and the client must
    # have received all of them: no server close ran that could have lost any.
    for truth in (mock(events={"orders": 3}), mock(events={"filled": 1})):
        verdict = judge(
            tmp_path,
            content=lines(*clean_points(), *clean),
            engine_summary=summary(**passing),
            truth=truth,
            configured=configured,
        )
        assert (verdict.verdict, verdict.reason) == (INCONCLUSIVE, "MOCK_COUNT_MISMATCH")
    short = [item for item in clean if item["metric"] != "pts_ws_tick"]
    short.append(point("pts_ws_tick", 2, 8))
    verdict = judge(
        tmp_path,
        content=lines(*clean_points(), *short),
        engine_summary=summary(**dict(passing, ticks=8)),
        truth=mock(**ORDER_TRUTH),
        configured=configured,
    )
    assert (verdict.verdict, verdict.reason) == (INCONCLUSIVE, "MOCK_COUNT_MISMATCH")
    # A connection can end with one tick written but not delivered.
    nine = [item for item in clean if item["metric"] != "pts_ws_tick"]
    nine.append(point("pts_ws_tick", 2, 9))
    verdict = judge(
        tmp_path,
        content=lines(*clean_points(), *nine),
        engine_summary=summary(**dict(passing, ticks=9)),
        truth=mock(**ORDER_TRUTH),
        configured=configured,
    )
    assert (verdict.verdict, verdict.reason) == (PASS, None)
    # Ticks nobody configured are not a pass either, even when both sides agree on them.
    verdict = judge(
        tmp_path,
        content=lines(*clean_points(), point("pts_ws_tick", 2, 10)),
        engine_summary=summary(ticks=10),
        truth=mock(events={"ticks": 10}),
        configured=spec(),
    )
    assert (verdict.verdict, verdict.reason) == (FAIL, "UNEXPECTED_EVENT")


def test_compile_counts_giving_up_and_server_pings():
    source = compile_ws(spec(max_reconnects=1, faults=WsFaults(server_ping_every_ms=5000))).source
    assert "ws.onping = () => { serverPings.add(1); }" in source
    assert "if (attempts >= CONFIG.maxReconnects) gaveUp.add(1)" in source
    assert '"maxReconnects": 1' in source


def message_before_close(second):
    """The one message that triggers a close_after=1 session."""
    return (
        point("pts_ws_sent", second, 1, offset_ms=60),
        point("pts_ws_ack", second, 1, offset_ms=62),
        point("pts_ws_ack_ms", second, 2, offset_ms=62),
    )


def exhausted_points():
    """A connection the server closed twice: it reconnected once, then gave up."""
    return (
        point("pts_ws_ready", 0, 1, offset_ms=50),
        *message_before_close(1),
        point("pts_ws_close_server", 1, 1, offset_ms=100),
        point("pts_ws_reconnect", 1, 1, offset_ms=20_000),
        point("pts_ws_ready", 1, 1, offset_ms=20_050),
        *message_before_close(2),
        point("pts_ws_close_server", 2, 1, offset_ms=100),
        point("pts_ws_gave_up", 2, 1, offset_ms=150),
    )


EXHAUSTED_SUMMARY = dict(
    ready=2,
    reconnects=1,
    server_closes=2,
    gave_up=1,
    client_closes=0,
    pings=0,
    pongs=0,
    sent=2,
    acks=2,
)
EXHAUSTED_TRUTH = dict(
    connections={"accepted": 2, "closed": 2, "server_closed": 2},
    heartbeat={"client_pings": 0, "pongs_sent": 0},
    messages={"received": 6, "client": 2},
    acks={"sent": 2},
    retries=[{"count": 1, "min_ms": 251, "max_ms": 262}],
)


def test_reconnect_limit_ends_a_connection_for_good(tmp_path):
    configured = spec(connections=1, max_reconnects=1, faults=WsFaults(close_after=1))
    # The connection used up its one reconnect, so it has no steady window left to check.
    verdict = judge(
        tmp_path,
        content=lines(*exhausted_points()),
        engine_summary=summary(**EXHAUSTED_SUMMARY),
        truth=mock(**EXHAUSTED_TRUTH),
        configured=configured,
        steady_rps=None,
    )
    assert (verdict.verdict, verdict.reason) == (PASS, None)
    # Giving up is only allowed after the limit is used, and no connection may reconnect
    # more often than the limit allows.
    twice = (
        *exhausted_points()[:-1],
        point("pts_ws_reconnect", 2, 1, offset_ms=20_000),
        point("pts_ws_ready", 2, 1, offset_ms=20_050),
        point("pts_ws_close_server", 3, 1, offset_ms=100),
        point("pts_ws_gave_up", 3, 1, offset_ms=150),
    )
    for points, changes, truth in (
        (
            (*exhausted_points()[:-1], point("pts_ws_gave_up", 2, 2, offset_ms=150)),
            dict(gave_up=2),
            mock(**EXHAUSTED_TRUTH),
        ),
        (
            twice,
            dict(reconnects=2, server_closes=3, ready=3),
            mock(
                **dict(
                    EXHAUSTED_TRUTH,
                    connections={"accepted": 3, "closed": 3, "server_closed": 3},
                )
            ),
        ),
    ):
        verdict = judge(
            tmp_path,
            content=lines(*points),
            engine_summary=summary(**dict(EXHAUSTED_SUMMARY, **changes)),
            truth=truth,
            configured=configured,
            steady_rps=None,
        )
        assert (verdict.verdict, verdict.reason) == (FAIL, "FAULT_COUNT_MISMATCH"), changes
    # Without a give-up, a run without a steady window stays inconclusive.
    verdict = judge(
        tmp_path,
        content=lines(*exhausted_points()[:-5]),
        engine_summary=summary(
            ready=2,
            reconnects=1,
            server_closes=1,
            client_closes=0,
            sent=1,
            acks=1,
            pings=0,
            pongs=0,
        ),
        truth=mock(
            connections={"accepted": 2, "closed": 1, "server_closed": 1},
            heartbeat={"client_pings": 0, "pongs_sent": 0},
            messages={"received": 5, "client": 1},
            acks={"sent": 1},
        ),
        configured=configured,
        steady_rps=None,
    )
    assert (verdict.verdict, verdict.reason) == (INCONCLUSIVE, "STEADY_WINDOW_TOO_SHORT")


def test_reconnect_backoff_doubles_each_wait_up_to_the_cap():
    backoff = spec(
        max_reconnects=3,
        reconnect_delay_ms=250,
        reconnect_max_delay_ms=1000,
        faults=WsFaults(close_after=1),
    )
    assert backoff.reconnect_delays == (250, 500, 1000)
    assert spec(reconnect_max_delay_ms=600).reconnect_delays == (250, 500, 600)
    assert spec().reconnect_delays == (250, 250, 250)
    source = compile_ws(backoff).source
    assert '"reconnectDelays": [250, 500, 1000]' in source
    assert "setTimeout(open, CONFIG.reconnectDelays[attempts - 1])" in source
    # The login carries the client's name, so the Mock can time each reconnect.
    assert "client:'c-' + __VU" in source


def retry_points():
    """A connection the server closed three times and reconnected from each time."""
    points = [point("pts_ws_ready", 0, 1, offset_ms=50)]
    for index in range(3):
        second = index + 1
        points += [
            *message_before_close(second),
            point("pts_ws_close_server", second, 1, offset_ms=100),
            point("pts_ws_reconnect", second, 1, offset_ms=20_000),
            point("pts_ws_ready", second, 1, offset_ms=20_050),
        ]
    points.append(point("pts_ws_close_client", 24, 1))
    return points


RETRY_SUMMARY = dict(
    ready=4, reconnects=3, server_closes=3, client_closes=1, sent=3, acks=3, pings=0, pongs=0
)
RETRY_TRUTH = dict(
    connections={"accepted": 4, "closed": 4, "server_closed": 3},
    heartbeat={"client_pings": 0, "pongs_sent": 0},
    messages={"received": 11, "client": 3},
    acks={"sent": 3},
)


def timed(*waits):
    return [{"count": 1, "min_ms": wait, "max_ms": wait + 10} for wait in waits]


def test_reconnect_waits_are_judged_from_the_mock_clock(tmp_path):
    backoff = dict(
        max_reconnects=3,
        reconnect_delay_ms=250,
        reconnect_max_delay_ms=1000,
        faults=WsFaults(close_after=1),
    )
    content = lines(*retry_points())
    # Each retry waited its own delay, give or take the close frame and the handshake.
    verdict = judge(
        tmp_path,
        content=content,
        engine_summary=summary(**RETRY_SUMMARY),
        truth=mock(**dict(RETRY_TRUTH, retries=timed(251, 503, 1010))),
        configured=spec(**backoff),
    )
    assert (verdict.verdict, verdict.reason) == (PASS, None)
    # A retry that came back sooner than its delay, or much later, breaks the backoff.
    for waits in ((240, 503, 1010), (251, 503, 1200)):
        verdict = judge(
            tmp_path,
            content=content,
            engine_summary=summary(**RETRY_SUMMARY),
            truth=mock(**dict(RETRY_TRUTH, retries=timed(*waits))),
            configured=spec(**backoff),
        )
        assert (verdict.verdict, verdict.reason) == (FAIL, "RECONNECT_DELAY"), waits
    # A reconnect the Mock did not time cannot be checked.
    verdict = judge(
        tmp_path,
        content=content,
        engine_summary=summary(**RETRY_SUMMARY),
        truth=mock(**dict(RETRY_TRUTH, retries=timed(251, 503))),
        configured=spec(**backoff),
    )
    assert (verdict.verdict, verdict.reason) == (INCONCLUSIVE, "MOCK_COUNT_MISMATCH")
    # Without backoff every retry waits the first delay.
    verdict = judge(
        tmp_path,
        content=content,
        engine_summary=summary(**RETRY_SUMMARY),
        truth=mock(**dict(RETRY_TRUTH, retries=timed(251, 250, 252))),
        configured=spec(max_reconnects=3, faults=WsFaults(close_after=1)),
    )
    assert (verdict.verdict, verdict.reason) == (PASS, None)


def test_server_pings_must_be_received_and_answered(tmp_path):
    configured = spec(faults=WsFaults(server_ping_every_ms=5000))
    answered = lines(*clean_points(), point("pts_ws_server_ping", 1, 4))
    verdict = judge(
        tmp_path,
        content=answered,
        engine_summary=summary(server_pings=4),
        truth=mock(heartbeat={"server_pings": 4, "pongs_received": 4}),
        configured=configured,
    )
    assert (verdict.verdict, verdict.reason) == (PASS, None)
    # The client did not see the pings, or did not answer them.
    for content, changes in (
        (clean_content(), dict(server_pings=0)),
        (answered, dict(server_pings=4)),
    ):
        verdict = judge(
            tmp_path,
            content=content,
            engine_summary=summary(**changes),
            truth=mock(heartbeat={"server_pings": 4, "pongs_received": 2}),
            configured=configured,
        )
        assert (verdict.verdict, verdict.reason) == (FAIL, "HEARTBEAT_LOST")
    # A ping nobody configured is not a pass either.
    verdict = judge(
        tmp_path,
        content=answered,
        engine_summary=summary(server_pings=4),
        truth=mock(heartbeat={"server_pings": 4, "pongs_received": 4}),
        configured=spec(),
    )
    assert (verdict.verdict, verdict.reason) == (FAIL, "UNEXPECTED_PING")


def test_samples_become_per_second_ws_message_batches(tmp_path):
    content = lines(
        point("pts_ws_sent", 0, 1),
        point("pts_ws_ack", 0, 1, offset_ms=110),
        point("pts_ws_ack_ms", 0, 2, offset_ms=110),
        point("pts_ws_sent", 1, 1),
        point("pts_ws_ack_timeout", 1, 1, offset_ms=900),
        point("pts_ws_sent", 2, 1),
        point("pts_ws_ack", 2, 1, offset_ms=110),
        point("pts_ws_ack_ms", 2, 3, offset_ms=110),
        point("pts_ws_ready", 0, 1, offset_ms=50),
        *heartbeat(),
        point("pts_ws_close_client", 2, 1, offset_ms=500),
        point("ws_connecting", 2, 1.5, offset_ms=150),
    )
    run = collect(tmp_path, content, summary(sent=3, timeouts=1))
    assert run.incomplete is False
    assert [batch.watermark for batch in run.batches] == [
        T0,
        T0 + timedelta(seconds=1),
        T0 + timedelta(seconds=2),
    ]
    assert {(p.protocol, p.metric_kind) for b in run.batches for p in b.points} == {
        ("ws", "message")
    }
    metrics = run.metrics
    assert (metrics.scheduled, metrics.sent, metrics.completed) == (3, 3, 3)
    # The Recorder counts a timeout as a failure as well.
    assert (metrics.success, metrics.timeout, metrics.failed) == (2, 1, 1)
    # The raw round trips of the two answered messages, in microseconds.
    assert run.stats.ack_ms == (2000, 3000)
    assert metrics.duration_count == 3
    stats = run.stats
    assert (stats.ready, stats.acks, stats.timeouts, stats.unexpected) == (1, 2, 1, 0)
    assert (stats.pings, stats.pongs, stats.ping_rtt_ms) == (1, 1, (1,))
    assert (stats.client_closes, stats.server_closes, stats.gaps, stats.duplicates) == (1, 0, 0, 0)


@pytest.mark.parametrize(
    "engine_summary",
    [
        summary(sent=3),
        summary(acks=1),
        summary(acks=3),
        summary(timeouts=1),
        summary(pings=2),
        summary(pongs=2),
        summary(ready=2),
        summary(client_closes=0),
        summary(reconnects=1),
    ],
)
def test_summary_disagreement_marks_the_run_incomplete(tmp_path, engine_summary):
    assert collect(tmp_path, clean_content(), engine_summary).incomplete is True


def test_missing_or_corrupt_sample_marks_the_run_incomplete(tmp_path):
    corrupt = json.dumps(
        {"type": "Point", "metric": "pts_ws_sent", "data": {"time": "x", "value": 1, "tags": {}}}
    )
    assert collect(tmp_path, clean_content() + corrupt + "\n", summary()).incomplete is True
    empty = collect(
        tmp_path, "", summary(sent=0, acks=0, pings=0, pongs=0, client_closes=0, ready=0)
    )
    assert empty.incomplete is False and empty.metrics.sent == 0


def judge(
    tmp_path, content=None, engine_summary=None, truth=None, configured=None, steady_rps=100.0
):
    run = collect(
        tmp_path, clean_content() if content is None else content, engine_summary or summary()
    )
    assert run.incomplete is False, "fixture must be complete"
    return judge_ws(
        configured or spec(), run, mock() if truth is None else truth, steady_rps=steady_rps
    )


def test_verdict_passes_when_mock_and_client_agree(tmp_path):
    verdict = judge(tmp_path)
    assert (verdict.verdict, verdict.reason) == (PASS, None)
    assert verdict.steady_rps == 100.0


def test_missing_mock_truth_or_incomplete_metrics_is_inconclusive(tmp_path):
    run = collect(tmp_path, clean_content(), summary())
    assert judge_ws(spec(), run, None, steady_rps=100.0).reason == "MOCK_TRUTH_MISSING"
    assert judge_ws(spec(), run, mock(), steady_rps=None).reason == "STEADY_WINDOW_TOO_SHORT"
    incomplete = collect(tmp_path, clean_content(), summary(sent=3))
    assert judge_ws(spec(), incomplete, mock(), steady_rps=100.0).reason == "METRICS_INCOMPLETE"


@pytest.mark.parametrize(
    ("truth", "reason"),
    [
        (
            mock(connections={"accepted": 2, "closed": 0, "auth_failed": 0, "server_closed": 0}),
            "MOCK_COUNT_MISMATCH",
        ),
        (
            mock(messages={"received": 2, "login": 1, "subscribe": 1, "client": 3, "invalid": 0}),
            "MOCK_COUNT_MISMATCH",
        ),
        (mock(acks={"sent": 3, "dropped": 0, "duplicated": 0}), "MOCK_COUNT_MISMATCH"),
        (mock(heartbeat={"client_pings": 2, "pongs_sent": 1}), "MOCK_COUNT_MISMATCH"),
        (mock(heartbeat={"client_pings": 1, "pongs_sent": 2}), "MOCK_COUNT_MISMATCH"),
    ],
)
def test_client_counts_must_match_mock_truth(tmp_path, truth, reason):
    verdict = judge(tmp_path, truth=truth)
    assert (verdict.verdict, verdict.reason) == (INCONCLUSIVE, reason)


def loss_content(pings=1, gaps=0, duplicates=0, server_closes=0, connect_failed=0):
    extra_ping = (point("pts_ws_ping", 1, 1, offset_ms=30_090),) if pings == 2 else ()
    return lines(
        point("pts_ws_sent", 0, 1),
        point("pts_ws_ack", 0, 1, offset_ms=110),
        point("pts_ws_ack_ms", 0, 2, offset_ms=110),
        point("pts_ws_sent", 1, 1),
        point("pts_ws_ack", 1, 1, offset_ms=110),
        point("pts_ws_ack_ms", 1, 2, offset_ms=110),
        point("pts_ws_ready", 0, 1, offset_ms=50),
        *heartbeat(),
        *extra_ping,
        point("pts_ws_ready", 2, server_closes, offset_ms=2195),
        point("pts_ws_close_client", 2, 1 - server_closes, offset_ms=2200),
        point("pts_ws_close_server", 2, server_closes, offset_ms=2190),
        point("pts_ws_reconnect", 2, server_closes, offset_ms=2200),
        point("pts_ws_gap", 2, gaps, offset_ms=2200),
        point("pts_ws_ack", 2, duplicates, offset_ms=2210),
        point("pts_ws_duplicate", 2, duplicates, offset_ms=2200),
        point("pts_ws_connect_failed", 2, connect_failed, offset_ms=2200),
    )


def loss_summary(pings=1, gaps=0, duplicates=0, server_closes=0, connect_failed=0):
    return summary(
        pings=pings,
        pongs=1,
        gaps=gaps,
        duplicates=duplicates,
        server_closes=server_closes,
        client_closes=1 - server_closes,
        reconnects=server_closes,
        ready=1 + server_closes,
        connect_failed=connect_failed,
        acks=2 + duplicates,
    )


def loss_truth(pings=1, duplicates=0, server_closes=0, **_unused):
    return mock(
        heartbeat={"client_pings": pings, "pongs_sent": 1},
        acks={"sent": 2 + duplicates, "dropped": 0, "duplicated": duplicates},
        connections={
            "accepted": 1 + server_closes,
            "closed": 1 + server_closes,
            "auth_failed": 0,
            "server_closed": server_closes,
        },
    )


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        (dict(pings=2), "HEARTBEAT_LOST"),
        (dict(gaps=1), "GAPS_DETECTED"),
        (dict(duplicates=1), "DUPLICATES_DETECTED"),
        (dict(server_closes=1), "UNEXPECTED_CLOSE"),
        (dict(connect_failed=1), "CONNECT_FAILED"),
    ],
)
def test_heartbeat_loss_gaps_duplicates_and_unexpected_closes_fail(tmp_path, changes, reason):
    verdict = judge(
        tmp_path,
        content=loss_content(**changes),
        engine_summary=loss_summary(**changes),
        truth=loss_truth(**changes),
    )
    assert (verdict.verdict, verdict.reason) == (FAIL, reason)


def test_timeouts_and_rate_deviation_fail(tmp_path):
    content = lines(
        *clean_points(),
        point("pts_ws_sent", 2, 1, offset_ms=2300),
        point("pts_ws_ack_timeout", 2, 1, offset_ms=4300),
    )
    verdict = judge(
        tmp_path,
        content=content,
        engine_summary=summary(sent=3, timeouts=1),
        truth=mock(messages={"received": 3, "login": 1, "subscribe": 1, "client": 3, "invalid": 0}),
    )
    assert (verdict.verdict, verdict.reason) == (FAIL, "ACK_TIMEOUT")
    assert judge(tmp_path, steady_rps=90.0).reason == "RATE_DEVIATION"
    assert judge(tmp_path, steady_rps=105.0).verdict == PASS


def test_unexpected_messages_fail(tmp_path):
    content = lines(
        *clean_points(),
        point("pts_ws_ack", 2, 1, offset_ms=495),
        point("pts_ws_unexpected", 2, 1, offset_ms=500),
    )
    verdict = judge(
        tmp_path,
        content=content,
        engine_summary=summary(acks=3),
        truth=mock(acks={"sent": 3, "dropped": 0, "duplicated": 0}),
    )
    assert (verdict.verdict, verdict.reason) == (FAIL, "UNEXPECTED_MESSAGE")


def test_dropped_acks_must_be_observed_as_gaps_and_timeouts(tmp_path):
    configured = spec(faults=WsFaults(drop_every=2))
    content = lines(
        point("pts_ws_sent", 0, 1),
        point("pts_ws_ack", 0, 1, offset_ms=110),
        point("pts_ws_ack_ms", 0, 2, offset_ms=110),
        point("pts_ws_sent", 1, 1, offset_ms=150),
        point("pts_ws_ack_timeout", 1, 1, offset_ms=2150),
        point("pts_ws_sent", 1, 1, offset_ms=300),
        point("pts_ws_ack", 1, 1, offset_ms=400),
        point("pts_ws_ack_ms", 1, 2, offset_ms=400),
        point("pts_ws_gap", 1, 1, offset_ms=2150),
        point("pts_ws_ready", 0, 1, offset_ms=50),
        *heartbeat(),
        point("pts_ws_close_client", 2, 1, offset_ms=2200),
    )
    truth = mock(
        messages={"received": 3, "login": 1, "subscribe": 1, "client": 3, "invalid": 0},
        acks={"sent": 2, "dropped": 1, "duplicated": 0},
    )
    verdict = judge(
        tmp_path,
        content=content,
        engine_summary=summary(sent=3, timeouts=1, gaps=1),
        truth=truth,
        configured=configured,
    )
    assert (verdict.verdict, verdict.reason) == (PASS, None)
    # The client saw the gap but not the timeout that the dropped ack must cause.
    without_timeout = content.replace('"pts_ws_ack_timeout"', '"pts_ws_ack_x"')
    verdict = judge(
        tmp_path,
        content=without_timeout,
        engine_summary=summary(sent=3, timeouts=0, gaps=1),
        truth=truth,
        configured=configured,
    )
    assert (verdict.verdict, verdict.reason) == (FAIL, "FAULT_COUNT_MISMATCH")
    # Three dropped acks behind a single timeout means two losses were never observed.
    hidden = truth | {"acks": {"sent": 2, "dropped": 3, "duplicated": 0, "reordered": 0}}
    verdict = judge(
        tmp_path,
        content=content,
        engine_summary=summary(sent=3, timeouts=1, gaps=1),
        truth=hidden,
        configured=configured,
    )
    assert (verdict.verdict, verdict.reason) == (FAIL, "FAULT_COUNT_MISMATCH")


def test_duplicates_must_match_the_mock_exactly(tmp_path):
    configured = spec(faults=WsFaults(duplicate_every=2))
    content = lines(
        *clean_points(),
        point("pts_ws_ack", 2, 1, offset_ms=495),
        point("pts_ws_duplicate", 2, 1, offset_ms=500),
    )
    # A Mock that reports a duplicate but only two sent acks disagrees with the client's three.
    verdict = judge(
        tmp_path,
        content=content,
        engine_summary=summary(acks=3, duplicates=1),
        truth=mock(acks={"sent": 2, "dropped": 0, "duplicated": 1}),
        configured=configured,
    )
    assert (verdict.verdict, verdict.reason) == (INCONCLUSIVE, "MOCK_COUNT_MISMATCH")
    duplicated = lines(
        point("pts_ws_sent", 0, 1),
        point("pts_ws_ack", 0, 1, offset_ms=110),
        point("pts_ws_ack_ms", 0, 2, offset_ms=110),
        point("pts_ws_ack", 0, 1, offset_ms=120),
        point("pts_ws_sent", 1, 1),
        point("pts_ws_ack", 1, 1, offset_ms=110),
        point("pts_ws_ack_ms", 1, 2, offset_ms=110),
        point("pts_ws_ready", 0, 1, offset_ms=50),
        *heartbeat(),
        point("pts_ws_duplicate", 2, 1, offset_ms=2200),
        point("pts_ws_close_client", 2, 1, offset_ms=2200),
    )
    truth = mock(acks={"sent": 3, "dropped": 0, "duplicated": 1})
    verdict = judge(
        tmp_path,
        content=duplicated,
        engine_summary=summary(acks=3, duplicates=1),
        truth=truth,
        configured=configured,
    )
    assert (verdict.verdict, verdict.reason) == (PASS, None)
    verdict = judge(
        tmp_path,
        content=duplicated,
        engine_summary=summary(acks=3, duplicates=1),
        truth=truth | {"acks": {"sent": 3, "dropped": 0, "duplicated": 2, "reordered": 0}},
        configured=configured,
    )
    assert (verdict.verdict, verdict.reason) == (FAIL, "FAULT_COUNT_MISMATCH")


def test_reordered_acks_must_match_the_mock_and_leave_no_gap(tmp_path):
    reordered = spec(faults=WsFaults(reorder_every=1))
    # The Mock sent one ack out of order and the client saw it fill the hole it left.
    verdict = judge(
        tmp_path,
        content=lines(*clean_points(), point("pts_ws_reordered", 1, 1, offset_ms=150)),
        engine_summary=summary(reordered=1),
        truth=mock(acks={"reordered": 1}),
        configured=reordered,
    )
    assert (verdict.verdict, verdict.reason) == (PASS, None)
    # A reorder the client did not recognise, or whose ack never arrived, is a count
    # disagreement: the judge cannot tell a misclassification from a loss.
    for content, engine_summary in (
        (clean_content(), summary()),
        (lines(*clean_points(), point("pts_ws_gap", 1, 1, offset_ms=150)), summary(gaps=1)),
    ):
        verdict = judge(
            tmp_path,
            content=content,
            engine_summary=engine_summary,
            truth=mock(acks={"reordered": 1}),
            configured=reordered,
        )
        assert (verdict.verdict, verdict.reason) == (INCONCLUSIVE, "MOCK_COUNT_MISMATCH")


def delayed_content(first_ms, second_ms):
    """The clean run with the two round trips replaced by the given milliseconds."""
    return lines(
        point("pts_ws_sent", 0, 1),
        point("pts_ws_ack", 0, 1, offset_ms=110),
        point("pts_ws_ack_ms", 0, first_ms, offset_ms=110),
        point("pts_ws_sent", 1, 1),
        point("pts_ws_ack", 1, 1, offset_ms=110),
        point("pts_ws_ack_ms", 1, second_ms, offset_ms=110),
        point("pts_ws_ready", 0, 1, offset_ms=50),
        *heartbeat(),
        point("pts_ws_close_client", 2, 1, offset_ms=2200),
    )


def test_distributed_delay_is_judged_against_the_mock_histogram(tmp_path):
    configured = spec(faults=WsFaults(delay_ms=100, delay_dist="exponential", seed=7))
    # The Mock delayed one ack by 50 ms and the other by 150 ms.
    histogram = [0] * 301
    histogram[50], histogram[150] = 1, 1
    truth = mock(delays=histogram)
    # Each round trip is its delay plus a fraction of a millisecond. The client timestamps
    # whole milliseconds, so a round trip is an integer that cannot round below its delay.
    verdict = judge(tmp_path, delayed_content(51, 151), truth=truth, configured=configured)
    assert (verdict.verdict, verdict.reason) == (PASS, None)
    assert verdict.delay.report() == {
        "count": 2,
        "applied_mean_ms": 100.0,
        "client_mean_ms": 101.0,
        "percentiles": [(50, 50, 51.0), (90, 150, 151.0), (99, 150, 151.0)],
        "ok": True,
    }
    # A round trip shorter than the delay the Mock applied was not caused by that delay.
    short = judge(tmp_path, delayed_content(41, 151), truth=truth, configured=configured)
    assert (short.verdict, short.reason) == (FAIL, "DELAY_NOT_OBSERVED")
    # The histogram must count one delay per ack the client did not see twice.
    extra = [0] * 301
    extra[50] = 3
    extra = judge(
        tmp_path, delayed_content(51, 151), truth=mock(delays=extra), configured=configured
    )
    assert (extra.verdict, extra.reason) == (INCONCLUSIVE, "MOCK_COUNT_MISMATCH")
    # A fixed delay only has to show in the median round trip.
    fixed = spec(faults=WsFaults(delay_ms=50))
    fixed_truth = mock(delays=[0] * 50 + [2])
    verdict = judge(tmp_path, delayed_content(51, 51), truth=fixed_truth, configured=fixed)
    assert (verdict.verdict, verdict.delay) == (PASS, None)
    instant = judge(tmp_path, delayed_content(2, 2), truth=fixed_truth, configured=fixed)
    assert (instant.verdict, instant.reason) == (FAIL, "DELAY_NOT_OBSERVED")


def test_reorder_samples_are_summed_and_checked_against_the_summary(tmp_path):
    content = lines(*clean_points(), point("pts_ws_reordered", 1, 1, offset_ms=150))
    run = collect(tmp_path, content, summary(reordered=1))
    assert run.incomplete is False and run.stats.reordered == 1
    assert collect(tmp_path, content, summary()).incomplete is True


def test_server_closes_must_be_observed_as_reconnects(tmp_path):
    configured = spec(faults=WsFaults(close_after=1))
    content = lines(
        point("pts_ws_sent", 0, 1),
        point("pts_ws_ack", 0, 1, offset_ms=110),
        point("pts_ws_ack_ms", 0, 2, offset_ms=110),
        point("pts_ws_sent", 1, 1, offset_ms=100),
        point("pts_ws_close_server", 1, 1, offset_ms=150),
        point("pts_ws_ack_timeout", 1, 1, offset_ms=2150),
        point("pts_ws_ready", 0, 1, offset_ms=50),
        point("pts_ws_ready", 1, 1, offset_ms=20_050),
        point("pts_ws_reconnect", 1, 1, offset_ms=20_000),
        *heartbeat(second=1),
        point("pts_ws_close_client", 2, 1, offset_ms=2200),
    )
    # The second message was in flight when the server closed, so the Mock never received it.
    engine_summary = summary(ready=2, reconnects=1, server_closes=1, acks=1, timeouts=1)
    truth = mock(
        connections={"accepted": 2, "closed": 2, "auth_failed": 0, "server_closed": 1},
        messages={"received": 5, "login": 2, "subscribe": 2, "client": 1, "invalid": 0},
        acks={"sent": 1, "dropped": 0, "duplicated": 0},
        # The Mock timed the reconnect from its close to the next login.
        retries=[{"count": 1, "min_ms": 251, "max_ms": 262}],
    )
    verdict = judge(
        tmp_path, content=content, engine_summary=engine_summary, truth=truth, configured=configured
    )
    assert (verdict.verdict, verdict.reason) == (PASS, None)
    # Two messages lost at one close is more than the fault model allows.
    lost = truth | {
        "messages": {"received": 0, "login": 2, "subscribe": 2, "client": 0, "invalid": 0}
    }
    verdict = judge(
        tmp_path, content=content, engine_summary=engine_summary, truth=lost, configured=configured
    )
    assert (verdict.verdict, verdict.reason) == (INCONCLUSIVE, "MOCK_COUNT_MISMATCH")
    # A server close the client did not reconnect from breaks the connection target.
    unreconnected = content.replace('"pts_ws_reconnect"', '"pts_ws_x"')
    verdict = judge(
        tmp_path,
        content=unreconnected,
        engine_summary=engine_summary | {"reconnects": 0},
        truth=truth,
        configured=configured,
    )
    assert (verdict.verdict, verdict.reason) == (FAIL, "FAULT_COUNT_MISMATCH")


def test_a_run_over_tls_needs_the_mock_authority_and_its_tls_counts(tmp_path):
    from pts_platform.engines.ws import run_ws

    secure = spec(url=URL.replace("ws://", "wss://"))
    assert secure.tls and not spec().tls
    assert '"url": "wss://127.0.0.1:19001/v1/ws?namespace=ws-1"' in compile_ws(secure).source
    recorder = Recorder(project_id="p", run_id="r", workload_id="w", shard_id="s", attempt=1)
    binary = tmp_path / "k6"
    binary.write_text("#!/usr/bin/env python3\nimport sys\nprint('k6 2.4.0')\nsys.exit(0)\n")
    binary.chmod(0o755)
    # Over TLS the authority is required; in plaintext one must not be handed over.
    with pytest.raises(ValueError, match="TLS_AUTHORITY_REQUIRED"):
        run_ws(secure, binary, tmp_path / "required", recorder)
    assert not (tmp_path / "required").exists()
    with pytest.raises(ValueError, match="TLS_AUTHORITY_UNEXPECTED"):
        run_ws(
            spec(),
            binary,
            tmp_path / "unexpected",
            recorder,
            ca_pem="-----BEGIN CERTIFICATE-----\nQUJD\n-----END CERTIFICATE-----\n",
        )
    # A Mock without TLS counts cannot confirm a TLS run, nor TLS counts a plaintext one.
    over_tls = mock() | {"tls": {"business_requests": 1, "handshakes": 1, "requests": {"1.3": 3}}}
    assert judge(tmp_path, truth=over_tls, configured=secure).verdict is PASS
    assert judge(tmp_path, configured=secure).reason == "TLS_TRUTH_MISMATCH"
    assert judge(tmp_path, truth=over_tls).reason == "TLS_TRUTH_MISMATCH"
    refused = mock() | {
        "tls": {"business_requests": 1, "handshakes": 1, "requests": {"1.3": 2, "1.1": 1}}
    }
    assert judge(tmp_path, truth=refused, configured=secure).reason == "TLS_TRUTH_MISMATCH"


@pytest.mark.parametrize("invalid", [float("inf"), float("nan"), 10**25, True])
def test_bad_ws_trends_leave_evidence_incomplete(tmp_path, invalid):
    from pts_platform.metrics import aggregate

    content = clean_content() + lines(point("pts_ws_ping_ms", 2, invalid))
    run = collect(tmp_path, content, summary())
    assert run.incomplete and run.metrics.incomplete
    assert aggregate(run.batches).incomplete


def test_connection_target_and_session_lifecycle_must_be_observed(tmp_path):
    # Both sides agree on one successful connection, but the workload asked for a hundred.
    assert judge(tmp_path, configured=spec(connections=100)).reason == "CONNECTION_TARGET"
    for broken in (
        mock(connections={"closed": 0}),
        mock(messages={"login": 0}),
        mock(messages={"subscribe": 0}),
        mock(heartbeat={"pongs_sent": True}),
        mock(acks={"sent": -1}),
        mock() | {"events": None},
    ):
        assert judge(tmp_path, truth=broken).verdict is INCONCLUSIVE


@pytest.mark.parametrize("rate", [float("nan"), float("inf"), -1, True])
def test_invalid_rate_is_inconclusive(tmp_path, rate):
    assert judge(tmp_path, steady_rps=rate).verdict is INCONCLUSIVE


def test_retry_histories_cannot_claim_impossible_attempts(tmp_path):
    config = spec(max_reconnects=3, faults=WsFaults(close_after=1))
    for invalid in (
        [{"count": 1, "min_ms": 270, "max_ms": 249}, *timed(251, 252)],
        [*timed(251, 252, 253), {"count": 0, "min_ms": 0, "max_ms": 0}],
        [{"count": 1, "min_ms": 250}],
        [{"count": 1, "min_ms": 251, "max_ms": 252}, {"count": 2, "min_ms": 251, "max_ms": 252}],
    ):
        verdict = judge(
            tmp_path,
            content=lines(*retry_points()),
            engine_summary=summary(**RETRY_SUMMARY),
            truth=mock(**dict(RETRY_TRUTH, retries=invalid)),
            configured=config,
        )
        assert verdict.verdict is INCONCLUSIVE


def test_order_or_periodic_events_cannot_silently_disappear(tmp_path):
    for faults in (
        WsFaults(events_per_order=3),
        WsFaults(server_ping_every_ms=5000),
        WsFaults(push_every_ms=100),
    ):
        assert judge(tmp_path, configured=spec(faults=faults)).verdict is not PASS


@pytest.mark.parametrize(
    "faults",
    [
        WsFaults(drop_every=2),
        WsFaults(duplicate_every=2),
        WsFaults(reorder_every=1),
        WsFaults(close_after=2),
    ],
)
def test_configured_ws_fault_cannot_disappear_from_both_sides(tmp_path, faults):
    # Both sides report two normal messages on one connection. Each configuration
    # above must have affected at least one of them.
    verdict = judge(tmp_path, configured=spec(faults=faults))
    assert (verdict.verdict, verdict.reason) == (FAIL, "FAULT_COUNT_MISMATCH")


def test_short_ws_session_may_finish_before_a_fault_is_due(tmp_path):
    for faults in (WsFaults(drop_every=3), WsFaults(duplicate_every=3), WsFaults(close_after=3)):
        assert judge(tmp_path, configured=spec(faults=faults)).verdict == PASS
