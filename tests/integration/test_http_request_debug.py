"""Exercise the control-plane route over a single real loopback fixture request."""

import hashlib
import json
import socket
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Event, Thread

import httpx
import pytest
from pts_platform.control_plane import app_from_environment

ROUTE = "/api/v1/projects/p1/http-request-debug"
EDITOR = "A" * 43
VIEWER = "B" * 43
AUTH = {"Authorization": f"Bearer {EDITOR}"}
SECRET = "private-fixture-value"
pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def mock_fixture():
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            # Simulate a fixture disconnect before sending HTTP response headers.
            self.close_connection = True

        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            requests.append((self.command, self.path, dict(self.headers), body))
            if self.path != "/v1/verify?namespace=b02":
                self.send_response(204)
                self.end_headers()
                return
            self.send_response(307)
            self.send_header("Location", f"/also-local?token={SECRET}")
            self.send_header("Set-Cookie", f"token={SECRET}")
            self.end_headers()
            self.wfile.write(SECRET.encode())

        def log_message(self, *_args):
            pass

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        try:
            yield server.server_port, requests
        finally:
            server.shutdown()
            thread.join()


@pytest.fixture
def app_client(tmp_path, monkeypatch):
    for name in (
        "PTS_PROJECT_WRITERS_FILE",
        "PTS_PROJECT_MEMBERSHIP_POSTGRES_DSN",
        "PTS_DATASET_POSTGRES_DSN",
        "PTS_EXECUTION_APPROVALS_FILE",
        "PTS_HTTP_DEBUG_FIXTURES_FILE",
    ):
        monkeypatch.delenv(name, raising=False)
    members = tmp_path / "members.json"
    members.write_text(
        json.dumps(
            [
                {
                    "member_id": role,
                    "token_sha256": hashlib.sha256(token.encode()).hexdigest(),
                    "project_roles": {"p1": role},
                }
                for role, token in (("editor", EDITOR), ("viewer", VIEWER))
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("PTS_PROJECT_MEMBERS_FILE", str(members))
    monkeypatch.setenv("PTS_DATASET_DB", str(tmp_path / "data.sqlite"))

    def create(port=None):
        if port is not None:
            path = tmp_path / "fixtures.json"
            path.write_text(
                json.dumps(
                    [{"project_id": "p1", "port": port, "path": "/v1/verify", "namespace": "b02"}]
                ),
                encoding="utf-8",
            )
            monkeypatch.setenv("PTS_HTTP_DEBUG_FIXTURES_FILE", str(path))
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app_from_environment()), base_url="http://test"
        )

    return create


def target(port):
    return f"http://127.0.0.1:{port}/v1/verify?namespace=b02"


async def test_imported_curl_debug_sends_one_request_and_returns_only_metadata(
    app_client, mock_fixture
):
    port, received = mock_fixture
    envelope = {
        "request_id": "draft1",
        "source": f"""curl '{target(port)}' --json '{{"b":"{SECRET}","a":1}}'""",
    }
    async with app_client(port) as client:
        import_route = ROUTE.replace("http-request-debug", "http-request-drafts")
        assert (await client.post(import_route, headers=AUTH, json=envelope)).status_code == 200
        assert received == []
        response = await client.post(ROUTE, headers=AUTH, json=envelope)

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    result = response.json()
    assert result == {"method": "POST", "status_code": 307, "elapsed_ms": result["elapsed_ms"]}
    assert 0 <= result["elapsed_ms"] < 3000
    assert SECRET not in response.text
    [(method, path, headers, body)] = received
    assert (method, path, body) == (
        "POST",
        "/v1/verify?namespace=b02",
        b'{"a":1,"b":"private-fixture-value"}',
    )
    normalized = {name.lower(): value for name, value in headers.items()}
    assert normalized["content-type"] == normalized["accept"] == "application/json"
    assert "authorization" not in normalized


async def test_draft_edit_with_secret_ref_cannot_send_to_debug(app_client, mock_fixture):
    port, received = mock_fixture
    import_route = ROUTE.replace("http-request-debug", "http-request-drafts")
    async with app_client(port) as client:
        imported = await client.post(
            import_route, headers=AUTH, json={"request_id": "d", "source": target(port)}
        )
        assert imported.status_code == 200
        draft = imported.json()
        draft["config"]["headers"] = [
            {"name": "Authorization", "value": {"secret_id": "test-token", "version": 1}}
        ]
        edited = await client.post(f"{import_route}/edit", headers=AUTH, json=draft)
        assert edited.status_code == 200
        assert received == []

        response = await client.post(ROUTE, headers=AUTH, json=edited.json())

    assert response.status_code == 422
    assert response.json() == {"detail": {"code": "HTTP_REQUEST_DRAFT_INVALID"}}
    assert received == []


@pytest.mark.parametrize(
    "auth,path,code",
    [
        ({}, ROUTE, 401),
        ({"Authorization": f"Bearer {VIEWER}"}, ROUTE, 403),
        (AUTH, ROUTE.replace("/p1/", "/p2/"), 403),
    ],
)
async def test_permission_checked_before_parsing_body(app_client, auth, path, code):
    async def unread_body():
        pytest.fail("unauthorized body was read")
        yield b""

    async with app_client(12345) as client:
        response = await client.post(
            path, headers={**auth, "Content-Type": "application/json"}, content=unread_body()
        )
    assert response.status_code == code
    assert SECRET not in response.text


@pytest.mark.parametrize("case", ["unconfigured", "origin", "path", "namespace", "extra-query"])
async def test_unapproved_target_never_connects(app_client, mock_fixture, monkeypatch, case):
    port, received = mock_fixture
    requested = target(port)
    if case == "origin":
        requested = requested.replace("127.0.0.1", "example.test")
    if case == "path":
        requested = requested.replace("/v1/verify", "/__admin/stats")
    if case == "namespace":
        requested = requested.replace("namespace=b02", "namespace=other")
    if case == "extra-query":
        requested += f"&token={SECRET}"

    def forbidden(*_args, **_kwargs):
        pytest.fail("denied request attempted to resolve or connect")

    async with app_client(None if case == "unconfigured" else port) as client:
        monkeypatch.setattr(socket, "getaddrinfo", forbidden)
        monkeypatch.setattr(socket.socket, "connect", forbidden)
        response = await client.post(
            ROUTE, headers=AUTH, json={"request_id": "d", "source": requested}
        )

    assert response.status_code == 403
    assert response.json() == {"detail": {"code": "HTTP_DEBUG_TARGET_DENIED"}}
    assert received == []


@pytest.mark.parametrize(
    "source,code,status",
    [
        ("curl '{url}' -X DELETE", "HTTP_DEBUG_REQUEST_UNSUPPORTED", 422),
        ("curl '{url}' -H 'Connection: upgrade'", "HTTP_DEBUG_REQUEST_UNSUPPORTED", 422),
        (
            "curl '{url}' -H 'Authorization: private-fixture-value'",
            "HTTP_REQUEST_DRAFT_INVALID",
            422,
        ),
    ],
)
async def test_unsupported_draft_stays_local(app_client, mock_fixture, source, code, status):
    port, received = mock_fixture
    async with app_client(port) as client:
        response = await client.post(
            ROUTE, headers=AUTH, json={"request_id": "d", "source": source.format(url=target(port))}
        )
    assert response.status_code == status
    assert response.json() == {"detail": {"code": code}}
    assert received == []


async def test_transport_error_is_redacted(app_client, mock_fixture):
    port, _ = mock_fixture
    async with app_client(port) as client:
        response = await client.post(
            ROUTE,
            headers=AUTH,
            json={"request_id": "d", "source": target(port), "expected_status": 200},
        )
    assert response.status_code == 502
    assert response.json() == {"detail": {"code": "HTTP_DEBUG_TRANSPORT_FAILED"}}


async def test_response_header_timeout_is_redacted(app_client, monkeypatch):
    received = Event()
    release = Event()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            received.set()
            release.wait(timeout=2)

    monkeypatch.setattr("pts_platform.http_spec.debug._TOTAL_SECONDS", 0.75)
    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        port = server.server_port
        thread = Thread(target=server.handle_request, daemon=True)
        thread.start()
        try:
            async with app_client(port) as client:
                response = await client.post(
                    ROUTE,
                    headers=AUTH,
                    json={"request_id": "d", "source": target(port), "expected_status": 200},
                )
            assert received.is_set()
            assert response.status_code == 504
            assert response.json() == {"detail": {"code": "HTTP_DEBUG_TIMEOUT"}}
        finally:
            release.set()
            thread.join(timeout=2)


@pytest.mark.parametrize(("expected", "passed"), [(307, True), (100, False), (599, False)])
async def test_debug_status_assertion_uses_only_response_status(
    app_client, monkeypatch, expected, passed
):
    requests = []

    class UnreadBody(httpx.AsyncByteStream):
        async def __aiter__(self):
            pytest.fail("debug read the response body")
            yield SECRET.encode()

    async def respond(request):
        requests.append(request)
        return httpx.Response(
            307,
            headers={"Location": f"/other?token={SECRET}", "Set-Cookie": f"token={SECRET}"},
            stream=UnreadBody(),
        )

    monkeypatch.setattr(
        httpx, "AsyncHTTPTransport", lambda **_options: httpx.MockTransport(respond)
    )
    async with app_client(12345) as client:
        response = await client.post(
            ROUTE,
            headers=AUTH,
            json={"request_id": "d", "source": target(12345), "expected_status": expected},
        )

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    result = response.json()
    assert result == {
        "method": "GET",
        "status_code": 307,
        "elapsed_ms": result["elapsed_ms"],
        "assertion_passed": passed,
    }
    assert SECRET not in response.text
    assert SECRET not in str(response.headers)
    [request] = requests
    assert str(request.url) == target(12345)


@pytest.mark.parametrize(
    "fields",
    [
        '"expected_status":99',
        '"expected_status":600',
        '"expected_status":true',
        '"expected_status":200.0',
        '"expected_status":"private-fixture-value"',
        '"expected_status":null',
        '"expected_status":{"body":"private-fixture-value"}',
        '"expected_status":200,"expected_status":201',
        '"response_body":"private-fixture-value"',
    ],
)
async def test_invalid_debug_assertion_rejected_before_request(app_client, monkeypatch, fields):
    def forbidden(**_options):
        pytest.fail("invalid assertion created an outbound transport")

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", forbidden)
    async with app_client(12345) as client:
        response = await client.post(
            ROUTE,
            headers={**AUTH, "Content-Type": "application/json"},
            content=f'{{"request_id":"d","source":"{target(12345)}",{fields}}}',
        )

    assert response.status_code == 422
    assert response.json() == {"detail": {"code": "HTTP_REQUEST_DRAFT_INVALID"}}


async def test_debug_submission_limit_includes_assertion(app_client, monkeypatch):
    def forbidden(**_options):
        pytest.fail("oversized submission created an outbound transport")

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", forbidden)
    draft = json.dumps({"request_id": "d", "source": target(12345)}).encode()
    assertion = b',"expected_status":200}'
    at_limit = draft[:-1].ljust(64 * 1024 - len(assertion)) + assertion
    async with app_client(12345) as client:
        response = await client.post(
            ROUTE,
            headers={**AUTH, "Content-Type": "application/json"},
            content=at_limit + b" ",
        )

    assert response.status_code == 413
    assert response.json() == {"detail": {"code": "HTTP_REQUEST_DRAFT_LIMIT_EXCEEDED"}}
