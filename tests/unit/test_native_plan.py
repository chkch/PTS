"""Formal rendering rejects unsupported settings before reading data."""

import pytest
from pts_platform.datasets.execution import DatasetExecutionConfig
from pts_platform.datasets.native_plan import render_plan
from pts_platform.http_spec.models import Header, HttpConfig, HttpRequestSpec, Layer
from pts_platform.http_spec.resolver import resolve_http
from pts_platform.leases.plan import DatasetExecutionPlan
from pts_platform.runner_proto import runner_pb2 as wire


@pytest.mark.parametrize(
    "settings,method",
    [
        ({"follow_redirects": True}, "GET"),
        ({"tls_verify": False}, "GET"),
        ({"retries": 1}, "GET"),
        ({"headers": [Header(name="host", value="override.example")]}, "GET"),
        ({"headers": [Header(name="x-token", value={"secret_id": "secret", "version": 1})]}, "GET"),
        ({}, "DELETE"),
    ],
)
def test_unsupported_formal_settings_never_load_rows(settings, method):
    snapshot = resolve_http(
        HttpRequestSpec(project_id="p", request_id="orders", method=method, path="/orders"),
        (
            Layer(
                scope="environment", config=HttpConfig(base_url="https://shop.example", **settings)
            ),
        ),
    )
    ref = {
        "project_id": "p",
        "dataset_id": "orders",
        "version": 1,
        "content_sha256": "a" * 64,
        "schema_sha256": "b" * 64,
    }
    plan = DatasetExecutionPlan(snapshot=snapshot, dataset=DatasetExecutionConfig(dataset_ref=ref))
    binding = plan.authorization("p", "SIT")
    command = wire.RunnerCommand(
        lease=wire.OpenLease(key=wire.LeaseKey(project_id="p", run_id="r", shard_id="s")),
        dataset_input=wire.DatasetInput(
            ref=wire.DatasetReference(**ref),
            start_row=2,
            end_row=4,
            read_policy=wire.DatasetReadPolicy(
                **plan.dataset.read_policy.model_dump(exclude_none=True)
            ),
        ),
        formal_plan=wire.FormalPlan(
            plan_sha256=binding.plan_sha256,
            target_origin=binding.target_origins[0],
            snapshot_json=snapshot.model_dump_json().encode(),
        ),
    )

    class UnexpectedStore:
        def read(self, *args):
            pytest.fail("an unsupported request tried to read data")

    with pytest.raises(ValueError, match="unsupported formal request settings"):
        render_plan(command, UnexpectedStore())
