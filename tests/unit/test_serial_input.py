"""Real immutable rows enter a serial transaction only through fixed declarations."""

import json
import socket
from datetime import UTC, datetime, timedelta

import pytest
import test_serial_data_variables as data_tests
from pts_platform.datasets.models import DatasetDefinition
from pts_platform.datasets.serial_input import prepare_serial_input
from pts_platform.datasets.storage import DatasetVersionStore
from pts_platform.http_spec.models import checksum
from pts_platform.leases.plan import SerialDatasetExecutionPlan
from pts_platform.runner_proto import runner_pb2 as wire

data_plan = data_tests.data_plan


@pytest.fixture
def serial_input(data_plan, tmp_path, monkeypatch):
    def no_network(*args, **kwargs):
        pytest.fail("parameter preparation attempted network access")

    monkeypatch.setattr(socket.socket, "connect", no_network)
    make, _, _ = data_plan
    plan, _, _ = make()
    store = DatasetVersionStore(tmp_path / "rows.sqlite")
    metadata = store.upload(
        "p1",
        DatasetDefinition(
            project_id="p1",
            dataset_id="data",
            version=1,
            format="csv",
            columns=[{"name": "account"}, {"name": "unused"}],
        ),
        b"account,unused\nzero,private-unused\none,private-unused\ntwo,private-unused\nthree,private-unused\nfour,private-unused\n",
    )
    raw = plan.model_dump(mode="json")
    raw["dataset"]["dataset_ref"] = metadata.ref.model_dump(mode="json")
    plan = SerialDatasetExecutionPlan.model_validate(raw)

    def command(plan=plan, start=1, end=5):
        msg = wire.RunnerCommand(
            command_id=1,
            notice_type=wire.LEASE_NOTICE_TYPE_RESERVED,
            lease=wire.OpenLease(
                key=wire.LeaseKey(project_id="p1", run_id="r", shard_id="s", attempt=1),
                fencing_token=1,
            ),
            dataset_input=wire.DatasetInput(
                ref=wire.DatasetReference(**plan.dataset.dataset_ref.model_dump()),
                start_row=start,
                end_row=end,
                read_policy=wire.DatasetReadPolicy(
                    **plan.dataset.read_policy.model_dump(exclude={"seed"})
                ),
            ),
            serial_plan=wire.SerialFormalPlan(
                plan_sha256=checksum(plan.model_dump(mode="json")),
                plan_json=plan.model_dump_json().encode(),
            ),
        )
        if plan.dataset.read_policy.seed is not None:
            msg.dataset_input.read_policy.seed = str(plan.dataset.read_policy.seed)
        msg.lease.expires_at.FromDatetime(datetime.now(UTC) + timedelta(minutes=1))
        return msg

    return store, plan, command


@pytest.mark.parametrize("random", [False, True])
def test_exact_allocated_rows_are_projected_without_unused_values(serial_input, random):
    store, plan, command = serial_input
    if random:
        raw = plan.model_dump(mode="json")
        raw["dataset"]["read_policy"].update(order="random", seed=7)
        plan = SerialDatasetExecutionPlan.model_validate(raw)
    output = prepare_serial_input(command(plan), store)
    data = json.loads(output)
    assert [row["row_index"] for row in data["rows"]] == [1, 2, 3, 4]
    sources = [row["source_row_index"] for row in data["rows"]]
    assert sorted(sources) == [1, 2, 3, 4]
    assert (sources != [1, 2, 3, 4]) == random
    names = ["zero", "one", "two", "three", "four"]
    assert [row["data"] for row in data["rows"]] == [
        {"account": names[source]} for source in sources
    ]
    assert b"private-unused" not in output
    assert prepare_serial_input(command(plan), store) == output


@pytest.mark.parametrize(
    "mode",
    [
        "command",
        "fence",
        "attempt",
        "notice",
        "legacy",
        "missing",
        "expiry",
        "digest",
        "ref",
        "policy",
        "project",
        "zero-rows",
        "many-rows",
        "huge-plan",
    ],
)
def test_invalid_binding_rejected_before_dataset_read(serial_input, mode, monkeypatch):
    store, _, command = serial_input
    msg = command()
    if mode == "command":
        msg.command_id = 0
    elif mode == "fence":
        msg.lease.fencing_token = 0
    elif mode == "attempt":
        msg.lease.key.attempt = 0
    elif mode == "notice":
        msg.notice_type = wire.LEASE_NOTICE_TYPE_CLOSED
    elif mode == "legacy":
        msg.formal_plan.SetInParent()
    elif mode == "missing":
        msg.ClearField("serial_plan")
    elif mode == "expiry":
        msg.lease.expires_at.FromDatetime(datetime.now(UTC) - timedelta(seconds=1))
    elif mode == "digest":
        msg.serial_plan.plan_sha256 = "0" * 64
    elif mode == "ref":
        msg.dataset_input.ref.version = 2
    elif mode == "policy":
        msg.dataset_input.read_policy.order = "random"
    elif mode == "project":
        msg.lease.key.project_id = "other"
    elif mode == "zero-rows":
        msg.dataset_input.end_row = 1
    elif mode == "many-rows":
        msg.dataset_input.end_row = 22
    elif mode == "huge-plan":
        msg.serial_plan.plan_json = b" " * (256 * 1024 + 1)
    monkeypatch.setattr(store, "read", lambda *_: pytest.fail("invalid command read parameters"))
    with pytest.raises(ValueError):
        prepare_serial_input(msg, store)
