"""Parameter file -> unique shard -> typed HTTP rendering -> controlled loopback."""

import hashlib
import hmac
import json
from urllib.request import Request, urlopen

from pts_platform.datasets.allocation import RowReader, plan_unique
from pts_platform.datasets.models import DatasetDefinition, ShardDemand
from pts_platform.datasets.parser import parse_dataset
from pts_platform.datasets.preview import preview_dataset
from pts_platform.http_spec.models import HttpConfig, HttpRequestSpec, Layer, ProfileRef, SecretRef
from pts_platform.http_spec.resolver import resolve_http
from pts_platform.http_spec.runtime import RuntimeSigner, prepare_request
from test_http_wire_contract import mock_sut


def test_unique_dataset_row_is_used_on_wire_without_consuming_preview():
    definition = DatasetDefinition.model_validate(
        {
            "project_id": "p1",
            "dataset_id": "orders",
            "version": 1,
            "format": "csv",
            "columns": [
                {"name": "account"},
                {"name": "quantity", "kind": "integer"},
                {"name": "symbol"},
            ],
        }
    )
    dataset = parse_dataset(b"account,quantity,symbol\nfirst,1,ABC\nb/b,2,A+B\n", definition)
    preview = preview_dataset(dataset)
    assert preview[1] == {"account": "[REDACTED]", "quantity": "[REDACTED]", "symbol": "[REDACTED]"}
    allocation = plan_unique(
        dataset.metadata,
        "p1",
        "run1",
        (
            ShardDemand(shard_id="s1", row_count=1),
            ShardDemand(shard_id="s2", row_count=1),
        ),
    ).allocations[1]
    runtime_row = RowReader(dataset, allocation).next_row()
    assert runtime_row.row_index == 1
    assert "b/b" not in repr(runtime_row)
    signer_ref = ProfileRef(asset_id="fixture-sign", version=1, content_sha256="b" * 64)
    with mock_sut() as (origin, events):
        config = HttpConfig.model_validate(
            {
                "base_url": origin + "/v1",
                "auth": {"kind": "bearer", "token": SecretRef(secret_id="token", version=1)},
                "signer_ref": signer_ref,
                "headers": [{"name": "Content-Type", "value": "application/json"}],
            }
        )
        spec = HttpRequestSpec.model_validate(
            {
                "project_id": "p1",
                "request_id": "place",
                "method": "POST",
                "path": "/orders/${data.account}",
                "query": [{"name": "tag", "value": "${data.symbol}"}],
                "body_json": '{"quantity":"${data.quantity}","note":"${data.account}"}',
            }
        )
        frozen = resolve_http(spec, (Layer(scope="environment", config=config),))

        def sign(request):
            payload = (
                request.method.encode() + request.url.removeprefix(origin).encode() + request.body
            )
            return (("X-Signature", hmac.new(b"fixture-key", payload, hashlib.sha256).hexdigest()),)

        prepared = prepare_request(
            frozen,
            {"data": runtime_row.as_variables()},
            secret_resolver=lambda *_: "fixture-token",
            signer=RuntimeSigner(signer_ref, sign),
        )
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
                "path": "/v1/orders/b%2Fb?tag=A%2BB",
                "body": {"quantity": 2, "note": "b/b"},
                "authorized": True,
                "signed": True,
                "removed_header": None,
                "source": None,
            }
        ]
        assert "b/b" not in dataset.model_dump_json()
        assert "fixture-token" not in frozen.model_dump_json()
