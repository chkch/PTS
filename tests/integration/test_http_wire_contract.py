"""One controlled loopback request; no external targets or performance claims."""

import hashlib
import hmac
import json
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.request import Request, urlopen

from pts_platform.http_spec.models import (
    HttpConfig,
    HttpRequestSpec,
    Layer,
    ProfileRef,
    SecretRef,
    Snapshot,
)
from pts_platform.http_spec.resolver import resolve_http
from pts_platform.http_spec.runtime import RuntimeSigner, prepare_request


@contextmanager
def mock_sut():
    events = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            payload = self.command.encode() + self.path.encode() + body
            expected = hmac.new(b"fixture-key", payload, hashlib.sha256).hexdigest()
            event = {
                "path": self.path,
                "body": json.loads(body),
                "authorized": self.headers.get("Authorization") == "Bearer fixture-token",
                "signed": hmac.compare_digest(self.headers.get("X-Signature", ""), expected),
                "removed_header": self.headers.get("X-Remove"),
                "source": self.headers.get("X-Source"),
            }
            events.append(event)
            self.send_response(200 if event["authorized"] and event["signed"] else 403)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"ok":true}')

        def log_message(self, *_):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    while server.server_address[1] == 50002:
        server.server_close()
        server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", events
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        assert not thread.is_alive()


def test_frozen_configuration_to_signed_loopback_request(tmp_path):
    secret_ref = SecretRef(secret_id="test-token", version=1)
    signer_ref = ProfileRef(asset_id="fixture-signer", version=1, content_sha256="c" * 64)
    with mock_sut() as (origin, events):
        layers = (
            Layer(
                scope="project",
                config=HttpConfig.model_validate(
                    {
                        "base_url": origin + "/v1",
                        "auth": {"kind": "bearer", "token": secret_ref},
                        "signer_ref": signer_ref,
                        "headers": [
                            {"name": "Content-Type", "value": "application/json"},
                            {"name": "X-Source", "value": "project"},
                            {"name": "X-Remove", "value": "remove"},
                        ],
                    }
                ),
            ),
            Layer(
                scope="api",
                config=HttpConfig.model_validate(
                    {
                        "headers": [
                            {"name": "x-source", "value": "${session.source}"},
                            {"name": "x-remove", "value": None},
                        ]
                    }
                ),
            ),
        )
        spec = HttpRequestSpec.model_validate(
            {
                "project_id": "project",
                "request_id": "place-order",
                "method": "POST",
                "path": "/orders/${txn.id}",
                "query": [{"name": "tag", "value": "${data.tag}"}, {"name": "tag", "value": "two"}],
                "body_json": '{"quantity":"${data.quantity}","note":"${data.note}"}',
            }
        )
        frozen = resolve_http(spec, layers)
        artifact = tmp_path / "snapshot.json"
        artifact.write_text(frozen.model_dump_json())
        restored = Snapshot.model_validate_json(artifact.read_text())
        secret_calls = []

        def secret(project_id, ref):
            assert project_id == "project" and ref == secret_ref
            secret_calls.append(1)
            return "fixture-token"

        def sign(prepared):
            payload = (
                prepared.method.encode()
                + prepared.url.removeprefix(origin).encode()
                + prepared.body
            )
            return (("X-Signature", hmac.new(b"fixture-key", payload, hashlib.sha256).hexdigest()),)

        prepared = prepare_request(
            restored,
            {
                "txn": {"id": "a/b"},
                "data": {"tag": "a+b c", "quantity": 3, "note": 'a"b'},
                "session": {"source": "api"},
            },
            secret_resolver=secret,
            signer=RuntimeSigner(signer_ref, sign),
        )
        # Test-only transport to a fixture created above, never a public execution API.
        with urlopen(
            Request(
                prepared.url,
                data=prepared.body,
                headers=dict(prepared.headers),
                method=prepared.method,
            ),
            timeout=2,
        ) as response:
            assert json.load(response) == {"ok": True}
        assert events == [
            {
                "path": "/v1/orders/a%2Fb?tag=a%2Bb+c&tag=two",
                "body": {"quantity": 3, "note": 'a"b'},
                "authorized": True,
                "signed": True,
                "removed_header": None,
                "source": "api",
            }
        ]
        assert secret_calls == [1]
        assert "fixture-token" not in repr(prepared)
        assert "Bearer fixture-token" not in artifact.read_text()
        assert restored == frozen
