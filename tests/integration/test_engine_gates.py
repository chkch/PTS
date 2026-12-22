"""Short, real k6 loopback regressions for TLS trust and WebSocket timer lifetimes."""

import os
from pathlib import Path
from urllib.request import Request

import pytest
from pts_platform.engines.load import LoadSpec, run_load
from pts_platform.engines.ws import WsFaults, WsSpec, run_ws
from pts_platform.metrics import Recorder

pytestmark = pytest.mark.skipif(
    os.environ.get("PTS_TEST_LOCAL_ENGINES") != "1",
    reason="enable with PTS_TEST_LOCAL_ENGINES=1 after make smoke-tools mock-build",
)


@pytest.fixture
def gate(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    import engine_gate

    return engine_gate


def recorder():
    return Recorder(project_id="p", run_id="r", workload_id="w", shard_id="s", attempt=1)


@pytest.mark.parametrize("profile", ["sparse", "backoff"])
def test_ws_short_stage_owns_its_timers(tmp_path, gate, profile):
    sparse = profile == "sparse"
    with gate.mock_session(tmp_path, "mock-ws", secure=False) as (origin, opener, _):
        spec = WsSpec(
            url=origin.replace("http://", "ws://") + f"/v1/ws?namespace={profile}",
            namespace=profile,
            connections=10 if sparse else 1,
            rate_msg_s=1 if sparse else 2,
            duration_seconds=5,
            faults=WsFaults(close_after=0 if sparse else 1),
            reconnect_delay_ms=60_000,
        )
        request = Request(
            origin + "/__admin/config?namespace=" + profile,
            data=spec.faults.model_dump_json().encode(),
        )
        with opener.open(request, timeout=2) as response:
            assert response.status == 200
        result = run_ws(spec, gate.K6, tmp_path / "client", recorder())
        truth = gate.mock_counts(opener, origin, profile, websocket=True)
    # A 60 s backoff must never outlive a 5 s stage or count as a reconnect.
    assert result.status == "COMPLETED" and result.wall_seconds < 15
    assert result.run.stats.reconnects == 0
    assert truth["connections"]["accepted"] == truth["connections"]["closed"] == spec.connections
    expected = 5 if sparse else 1
    assert (
        result.run.metrics.sent == result.run.stats.acks == truth["messages"]["client"] == expected
    )


def test_https_rejects_a_different_mock_authority(tmp_path, gate):
    # Take a genuine CA from another fixture. Successful TLS connections to the first
    # fixture must be impossible for a client given this unrelated authority.
    with gate.mock_session(tmp_path, "mock-http", secure=True) as (_, _, other_ca):
        pass
    with gate.mock_session(tmp_path, "mock-http", secure=True) as (origin, opener, authority):
        assert authority != other_ca
        spec = LoadSpec(
            url=origin + "/v1/echo?namespace=untrusted",
            rate_rps=2,
            duration_seconds=5,
            warmup_seconds=0,
        )
        result = run_load(spec, gate.K6_TLS, tmp_path / "client", recorder(), ca_pem=other_ca)
        truth = gate.mock_counts(opener, origin, "untrusted")
    assert result.run is not None and not result.run.incomplete
    assert result.run.metrics.sent == result.run.metrics.failed > 0
    assert result.run.metrics.success == truth["received"] == truth["tls"]["business_requests"] == 0
