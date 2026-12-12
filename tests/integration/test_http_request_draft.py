"""Exercise B02 through the deployed control-plane ASGI factory."""

import hashlib
import json

import httpx
import pytest
from pts_platform.control_plane import app_from_environment
from pts_platform.http_spec.models import HttpConfig, HttpRequestSpec, Layer
from pts_platform.http_spec.resolver import resolve_http
from pts_platform.http_spec.runtime import prepare_request

ROUTE = "/api/v1/projects/p1/http-request-drafts"
TOKEN = "A" * 43
VIEWER = "B" * 43
AUTH = {"Authorization": f"Bearer {TOKEN}"}
pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def client(tmp_path, monkeypatch):
    members = tmp_path / "members.json"
    members.write_text(
        json.dumps(
            [
                {
                    "member_id": "editor",
                    "token_sha256": hashlib.sha256(TOKEN.encode()).hexdigest(),
                    "project_roles": {"p1": "editor"},
                },
                {
                    "member_id": "viewer",
                    "token_sha256": hashlib.sha256(VIEWER.encode()).hexdigest(),
                    "project_roles": {"p1": "viewer"},
                },
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("PTS_PROJECT_MEMBERS_FILE", str(members))
    monkeypatch.setenv("PTS_DATASET_DB", str(tmp_path / "data.sqlite"))
    for name in (
        "PTS_PROJECT_WRITERS_FILE",
        "PTS_PROJECT_MEMBERSHIP_POSTGRES_DSN",
        "PTS_DATASET_POSTGRES_DSN",
        "PTS_EXECUTION_APPROVALS_FILE",
    ):
        monkeypatch.delenv(name, raising=False)
    app = app_from_environment()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as session:
        yield session


def prepared(response):
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    data = response.json()
    spec = HttpRequestSpec.model_validate(data["spec"])
    config = HttpConfig.model_validate(data["config"])
    assert (spec.project_id, spec.request_id) == ("p1", "draft1")
    return prepare_request(resolve_http(spec, (Layer(scope="api", config=config),)), {})


async def test_url_draft_round_trips_via_s002(client):
    response = await client.post(
        ROUTE,
        headers=AUTH,
        json={
            "request_id": "draft1",
            "source": "https://example.test:8443/v1/a%2Fb?tag=first&tag=two+words&blank=",
        },
    )
    request = prepared(response)
    assert (request.method, request.url, request.body) == (
        "GET",
        "https://example.test:8443/v1/a%2Fb?tag=first&tag=two+words&blank=",
        None,
    )


@pytest.mark.parametrize(
    "curl,method,headers",
    [
        (
            "curl --url='https://example.test/v1' \\\n"
            "  -H 'X-Note: a; b | c' -XPATCH --json '{\"b\":2,\"a\":1}'",
            "PATCH",
            {
                "accept": "application/json",
                "content-type": "application/json",
                "x-note": "a; b | c",
            },
        ),
        (
            "curl 'https://example.test/v1' -H 'Content-Type: application/json' "
            """--data-raw "{\\"a\\":1,\\"b\\":2}" """,
            "POST",
            {"content-type": "application/json"},
        ),
        (
            """curl -d '{"a":1,"b":2}' https://example.test/v1""",
            "POST",
            {"content-type": "application/x-www-form-urlencoded"},
        ),
    ],
)
async def test_curl_draft_round_trips_via_s002(client, curl, method, headers):
    request = prepared(
        await client.post(ROUTE, headers=AUTH, json={"request_id": "draft1", "source": curl})
    )
    assert (request.method, request.url, dict(request.headers), request.body) == (
        method,
        "https://example.test/v1",
        headers,
        b'{"a":1,"b":2}',
    )


@pytest.mark.parametrize(
    "source",
    [
        "https://private-value@example.test/a",
        "https://example.test/#private-value",
        "https://example.test/a?key=%FF",
        "https://example.test/a%ZZ",
        "https://example.test]/a",
        "https://[::1]example.test/a",
        "https://example.test/a?name=%24%7Benv.private_value%7D",
        "curl https://example.test -H 'Content-Length: 22' --json 'null'",
        "curl https://example.test -H 'Authorization: Bearer private-value'",
        "curl https://example.test -H 'Cookie: private-value'",
        "curl https://example.test -H @private-value",
        "curl https://example.test --data-binary @private-value",
        "curl https://example.test --json @-",
        "curl https://example.test --config=private-value",
        "curl https://example.test --user private-value",
        "curl https://example.test --next https://second.test",
        "curl https://example.test https://second.test",
        "curl https://example.test ; echo private-value",
        "curl https://example.test\necho private-value",
        'curl "https://example.test/$(echo private-value)"',
        'curl "https://example.test/`echo private-value`"',
        "curl 'https://example.test/[1-9]'",
        "curl https://example.test -H 'A: first' -H 'a: private-value'",
        "curl https://example.test -H 'X-Note:'",
        "curl https://example.test -H 'X-Note: line\r\nprivate-value'",
        'curl https://example.test --json \'{"a":1,"a":2}\'',
        "curl https://example.test --json '\"\\ud800\"'",
        "curl https://example.test --json 'null' --data 'null'",
        "curl https://example.test --json '${env.private_value}'",
    ],
)
async def test_import_rejects_unsupported_input_with_a_fixed_error(client, source):
    response = await client.post(
        ROUTE, headers=AUTH, json={"request_id": "draft1", "source": source}
    )
    assert response.status_code == 422
    assert response.json() == {"detail": {"code": "HTTP_REQUEST_DRAFT_INVALID"}}


@pytest.mark.parametrize(
    "route,auth,status",
    [
        (ROUTE, {}, 401),
        (ROUTE, {"Authorization": f"Bearer {VIEWER}"}, 403),
        (ROUTE.replace("/p1/", "/p2/"), AUTH, 403),
    ],
)
async def test_project_permission_precedes_reading_the_input(client, route, auth, status):
    async def unread_body():
        pytest.fail("unauthorized body was read")
        yield b""

    response = await client.post(route, headers=auth, content=unread_body())
    assert response.status_code == status


@pytest.mark.parametrize(
    "content,extra_headers,status,suffix",
    [
        (b" " * 65537, {}, 413, "LIMIT_EXCEEDED"),
        (b"private-value", {"Content-Encoding": "gzip"}, 415, "FORMAT_UNSUPPORTED"),
        (b'{"source":"private-value","source":null}', {}, 422, "INVALID"),
        (b'{"source":true,"request_id":"private-value"}', {}, 422, "INVALID"),
    ],
)
async def test_import_envelope_is_bounded_and_fails_without_echo(
    client, content, extra_headers, status, suffix
):
    response = await client.post(
        ROUTE,
        headers={**AUTH, "Content-Type": "application/json", **extra_headers},
        content=content,
    )
    assert response.status_code == status
    assert response.json() == {"detail": {"code": f"HTTP_REQUEST_DRAFT_{suffix}"}}


async def test_import_does_not_invoke_a_process_resolve_dns_or_connect(client, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("draft import attempted to invoke a process or access the target")

    with monkeypatch.context() as guard:
        guard.setattr("subprocess.Popen", unexpected)
        guard.setattr("socket.getaddrinfo", unexpected)
        guard.setattr("socket.socket.connect", unexpected)
        response = await client.post(
            ROUTE,
            headers=AUTH,
            json={"request_id": "draft1", "source": "curl https://example.test/v1"},
        )
    assert response.status_code == httpx.codes.OK
