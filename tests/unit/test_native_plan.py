"""Pure formal plan rendering through the Runner command entry point."""

import json
import socket

import pytest
from pts_platform.datasets.execution import DatasetExecutionConfig
from pts_platform.datasets.models import DatasetDefinition
from pts_platform.datasets.native_plan import render_plan
from pts_platform.datasets.parser import DatasetError
from pts_platform.datasets.storage import DatasetVersionStore
from pts_platform.http_spec.assets import HttpDraftVersionStore
from pts_platform.http_spec.draft import HttpRequestDraft
from pts_platform.http_spec.models import Header, HttpConfig, HttpRequestSpec, Layer, checksum
from pts_platform.http_spec.resolver import resolve_http
from pts_platform.leases.models import LeaseError
from pts_platform.leases.plan import DatasetExecutionPlan, PublishedDatasetExecutionPlan
from pts_platform.runner_proto import runner_pb2 as wire
from pts_platform.version_storage import SQLiteVersionRows, VersionTable


@pytest.fixture
def saved_inputs(tmp_path, monkeypatch):
    def no_network(*args, **kwargs):
        pytest.fail("pure rendering attempted target network access")

    monkeypatch.setattr(socket, "getaddrinfo", no_network)
    monkeypatch.setattr(socket.socket, "connect", no_network)
    monkeypatch.setattr(socket.socket, "connect_ex", no_network)
    path = tmp_path / "versions.sqlite"
    drafts = HttpDraftVersionStore(
        SQLiteVersionRows(path, VersionTable.HTTP_DRAFT),
        SQLiteVersionRows(path, VersionTable.HTTP_PUBLICATION),
    )
    draft = HttpRequestDraft(
        spec=HttpRequestSpec(
            project_id="p",
            request_id="orders",
            method="POST",
            path="/orders/a%2Fb",
            query=[{"name": "item", "value": "a/b"}],
            body_json='{"quantity":2}',
        ),
        config=HttpConfig(
            base_url="https://shop.example",
            headers=[Header(name="x-item", value="a/b")],
        ),
    )
    store = DatasetVersionStore(path)
    definition = DatasetDefinition(
        project_id="p",
        dataset_id="orders",
        version=1,
        format="csv",
        columns=[{"name": "item"}, {"name": "quantity", "kind": "integer"}],
    )
    old = store.upload("p", definition, b"item,quantity\nfirst,1\na/b,2\nc d,3\nlast,4\n")
    store.upload(
        "p",
        definition.model_copy(update={"version": 2}),
        b"item,quantity\nfirst,1\nnew,8\nnewer,9\nlast,4\n",
    )
    return drafts, draft, store, DatasetExecutionConfig(dataset_ref=old.ref)


def publish(drafts, draft, version):
    saved = drafts.save("p", "orders", version, draft)
    drafts.publish("p", "orders", version, saved.content_sha256)
    return drafts.snapshot_published("p", "orders", version, saved.content_sha256)


def command_for(plan):
    approved = plan.authorization("p", "SIT")
    return wire.RunnerCommand(
        lease=wire.OpenLease(key=wire.LeaseKey(project_id="p", run_id="r", shard_id="s")),
        dataset_input=wire.DatasetInput(
            ref=wire.DatasetReference(**plan.dataset.dataset_ref.model_dump()),
            start_row=1,
            end_row=3,
            read_policy=wire.DatasetReadPolicy(
                **plan.dataset.read_policy.model_dump(exclude_none=True)
            ),
        ),
        formal_plan=wire.FormalPlan(
            plan_sha256=approved.plan_sha256,
            target_origin=approved.target_origins[0],
            snapshot_json=plan.snapshot.model_dump_json().encode(),
        ),
    )


@pytest.fixture
def published_command(saved_inputs):
    drafts, draft, store, dataset = saved_inputs
    snapshot = publish(drafts, draft, 1)
    return command_for(PublishedDatasetExecutionPlan(snapshot=snapshot, dataset=dataset)), store


@pytest.mark.parametrize("published", [True, False], ids=["published", "legacy"])
def test_renders_only_frozen_request_and_assigned_rows(saved_inputs, published):
    drafts, draft, store, dataset = saved_inputs
    if published:
        snapshot = publish(drafts, draft, 1)
        plan = PublishedDatasetExecutionPlan(snapshot=snapshot, dataset=dataset)
    else:
        spec = HttpRequestSpec(
            project_id="p",
            request_id="orders",
            method="POST",
            path="/orders/${data.item}",
            query=[{"name": "item", "value": "${data.item}"}],
            body_json='{"quantity":"${data.quantity}"}',
        )
        config = HttpConfig(
            base_url="https://shop.example",
            headers=[Header(name="x-item", value="${data.item}")],
            connect_timeout_ms=200,
            request_timeout_ms=500,
        )
        snapshot = resolve_http(spec, (Layer(scope="api", config=config),))
        plan = DatasetExecutionPlan(snapshot=snapshot, dataset=dataset)
    command = command_for(plan)
    newer_spec = draft.spec.model_copy(update={"path": "/changed"})
    drafts.save("p", "orders", 2, draft.model_copy(update={"spec": newer_spec}))

    assert json.loads(render_plan(command, store)) == {
        "connect_timeout_ms": snapshot.payload.config.connect_timeout_ms,
        "request_timeout_ms": snapshot.payload.config.request_timeout_ms,
        "rows": [
            {
                "index": 1,
                "method": "POST",
                "url": "https://shop.example/orders/a%2Fb?item=a%2Fb",
                "headers": {"x-item": "a/b"},
                "body": '{"quantity":2}',
            },
            {
                "index": 2,
                "method": "POST",
                "url": (
                    "https://shop.example/orders/a%2Fb?item=a%2Fb"
                    if published
                    else "https://shop.example/orders/c%20d?item=c+d"
                ),
                "headers": {"x-item": "a/b" if published else "c d"},
                "body": '{"quantity":2}' if published else '{"quantity":3}',
            },
        ],
    }


@pytest.mark.parametrize(
    ("field", "value", "error"),
    [
        ("project_id", "other", "publication must match the resolved request"),
        ("request_id", "other", "publication must match the resolved request"),
        ("status", "draft", "Input should be 'published'"),
        ("version", 0, "greater than 0"),
        ("content_sha256", "invalid", "String should match pattern"),
        ("content_sha256", "0" * 64, "snapshot digest mismatch"),
    ],
)
def test_rechecks_publication(published_command, field, value, error):
    command, _ = published_command
    snapshot = json.loads(command.formal_plan.snapshot_json)
    snapshot["payload"]["publication"][field] = value
    command.formal_plan.snapshot_json = json.dumps(snapshot).encode()
    with pytest.raises(ValueError, match=error):
        render_plan(command, UnexpectedStore())


def test_rejects_another_published_version_with_identical_content(saved_inputs):
    drafts, draft, _, dataset = saved_inputs
    first = publish(drafts, draft, 1)
    second = publish(drafts, draft, 2)
    assert second.payload.publication.content_sha256 == first.payload.publication.content_sha256
    command = command_for(PublishedDatasetExecutionPlan(snapshot=first, dataset=dataset))
    command.formal_plan.snapshot_json = second.model_dump_json().encode()
    with pytest.raises(ValueError, match="formal plan binding mismatch"):
        render_plan(command, UnexpectedStore())


@pytest.mark.parametrize(
    "change",
    [
        "digest",
        "origin",
        "legacy",
        "dataset_version",
        "dataset_content",
        "dataset_schema",
        "policy",
    ],
)
def test_rechecks_original_plan_binding(published_command, change):
    command, _ = published_command
    if change == "digest":
        command.formal_plan.plan_sha256 = "0" * 64
    elif change == "origin":
        command.formal_plan.target_origin = "https://other.example"
    elif change == "legacy":
        snapshot = json.loads(command.formal_plan.snapshot_json)
        del snapshot["payload"]["publication"]
        snapshot["digest"] = checksum(snapshot["payload"])
        command.formal_plan.snapshot_json = json.dumps(snapshot).encode()
    elif change == "dataset_version":
        command.dataset_input.ref.version = 2
    elif change == "dataset_content":
        command.dataset_input.ref.content_sha256 = "0" * 64
    elif change == "dataset_schema":
        command.dataset_input.ref.schema_sha256 = "0" * 64
    else:
        command.dataset_input.read_policy.exhaustion = "stop_chain"
    with pytest.raises(ValueError, match="formal plan binding mismatch"):
        render_plan(command, UnexpectedStore())


@pytest.mark.parametrize("change", ["lease", "dataset"])
def test_rejects_cross_project_command(published_command, change):
    command, _ = published_command
    if change == "lease":
        command.lease.key.project_id = "other"
    else:
        command.dataset_input.ref.project_id = "other"
    with pytest.raises(LeaseError, match="PERMISSION_DENIED"):
        render_plan(command, UnexpectedStore())


@pytest.mark.parametrize(
    ("start", "end", "error", "message"),
    [
        (-1, 3, ValueError, "greater than or equal to 0"),
        (2, 2, ValueError, "invalid allocation interval"),
        (1, 22, ValueError, "unsupported formal plan"),
        (1, 5, DatasetError, "DATASET_ALLOCATION_MISMATCH"),
    ],
)
def test_rejects_invalid_shard(published_command, start, end, error, message):
    command, store = published_command
    command.dataset_input.start_row = start
    command.dataset_input.end_row = end
    with pytest.raises(error, match=message):
        render_plan(command, store if error is DatasetError else UnexpectedStore())


def test_published_secret_ref_keeps_existing_fail_closed_behavior(saved_inputs):
    drafts, draft, _, dataset = saved_inputs
    ref = {"secret_id": "synthetic", "version": 2}
    config = draft.config.model_copy(update={"headers": (Header(name="authorization", value=ref),)})
    snapshot = publish(drafts, draft.model_copy(update={"config": config}), 1)
    command = command_for(PublishedDatasetExecutionPlan(snapshot=snapshot, dataset=dataset))
    with pytest.raises(ValueError, match="unsupported formal request settings"):
        render_plan(command, UnexpectedStore())
    assert (
        json.loads(command.formal_plan.snapshot_json)["payload"]["config"]["headers"][0]["value"]
        == ref
    )


class UnexpectedStore:
    def read(self, *args):
        pytest.fail("an invalid request tried to read data")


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
    with pytest.raises(ValueError, match="unsupported formal request settings"):
        render_plan(command_for(plan), UnexpectedStore())
