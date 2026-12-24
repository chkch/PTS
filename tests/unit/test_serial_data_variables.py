"""Pinned dataset column declarations bind only ephemeral per-transaction values."""

import base64
import json
import subprocess
import sys

import pytest
from pts_platform.http_spec.assets import HttpDraftVersionStore
from pts_platform.http_spec.draft import HttpRequestDraft
from pts_platform.http_spec.models import canonical
from pts_platform.http_spec.runtime import PreparationError
from pts_platform.http_spec.scenarios import (
    HttpScenarioDraftVersionStore,
    SerialHttpScenarioDraft,
    SerialHttpStepResponse,
    prepare_next_serial_step,
    prepare_serial_http_request,
)
from pts_platform.leases.plan import SerialDatasetExecutionPlan
from pts_platform.serial_runtime import MAX_VARIABLE_BYTES, SerialTransaction
from pts_platform.version_storage import SQLiteVersionRows, VersionTable
from pydantic import ValidationError


@pytest.fixture
def data_plan(tmp_path):
    path = tmp_path / "assets.sqlite"
    assets = HttpDraftVersionStore(
        SQLiteVersionRows(path, VersionTable.HTTP_DRAFT),
        SQLiteVersionRows(path, VersionTable.HTTP_PUBLICATION),
    )
    scenarios = HttpScenarioDraftVersionStore(
        SQLiteVersionRows(path, VersionTable.HTTP_SCENARIO_DRAFT), assets
    )
    refs = []
    for name, key in (("login", "account"), ("orders", "id")):
        draft = HttpRequestDraft.model_validate(
            {
                "spec": {
                    "project_id": "p1",
                    "request_id": name,
                    "path": "/" + name,
                    "query": [{"name": key, "value": "fixed"}],
                },
                "config": {"base_url": "https://example.test"},
            }
        )
        saved = assets.save("p1", name, 1, draft)
        refs.append(assets.publish("p1", name, 1, saved.content_sha256).model_dump(mode="json"))

    def make(*, version=1, data=True, column="account", first=None):
        first_step = refs[0] | {"extract": {"token": "$.token"}}
        if data:
            first_step |= {
                "data_variables": {"account": column},
                "query_bindings": {"account": "account"},
            }
        first_step.update(first or {})
        draft = SerialHttpScenarioDraft.model_validate(
            {
                "mode": "serial",
                "steps": [
                    first_step,
                    refs[1]
                    | {
                        "variables": {"id": "${txn.token}"},
                        "query_bindings": {"id": "id"},
                        "body_assertion": {"path": "$.ok", "equals": True},
                    },
                ],
            }
        )
        saved = scenarios.save("p1", "chain", version, draft)
        snapshot = scenarios.snapshot("p1", "chain", version, saved.content_sha256)
        plan = SerialDatasetExecutionPlan(
            snapshot=snapshot,
            dataset={
                "dataset_ref": {
                    "project_id": "p1",
                    "dataset_id": "data",
                    "version": 1,
                    "content_sha256": "a" * 64,
                    "schema_sha256": "b" * 64,
                }
            },
        )
        return plan, saved, draft

    return make, scenarios, path


@pytest.mark.parametrize(
    "value,encoded",
    [
        (0, "0"),
        (False, "false"),
        ("", ""),
        ("a/b ?#", "a%2Fb+%3F%23"),
        ("${env.any}", "%24%7Benv.any%7D"),
        ("中文", "%E4%B8%AD%E6%96%87"),
    ],
)
def test_fixed_data_column_is_bound_once_as_a_literal_without_persistence(
    data_plan, value, encoded
):
    make, _, path = data_plan
    plan, _, _ = make()
    row = {"account": value, "unused": "private-unmapped-data"}
    runtime = SerialTransaction.from_plan(plan, data_values=row)
    assert runtime._data == {"account": value}
    row["account"] = "changed-outside"
    first = runtime.prepare()
    assert first.request.url == "https://example.test/login?account=" + encoded
    assert "private-unmapped-data" not in str(first.private_payload())
    assert "changed-outside" not in repr(first)
    runtime.observe(SerialHttpStepResponse(True, b'{"token":"txn-runtime-value"}', 200))
    second = runtime.prepare()
    assert second.request.url.endswith("id=txn-runtime-value")
    runtime.observe(SerialHttpStepResponse(True, b'{"ok":true}', 200))
    assert runtime._data == runtime._variables == {}
    assert runtime.prepare() is None
    assert b"txn-runtime-value" not in path.read_bytes()


@pytest.mark.parametrize(
    "row,code",
    [
        ({}, "SERIAL_DATA_VARIABLE_MISSING"),
        ({"account": None}, "SERIAL_DATA_VARIABLE_MISSING"),
        ({"account": {}}, "VARIABLE_TYPE"),
        ({"account": []}, "VARIABLE_TYPE"),
        ({"account": float("nan")}, "SERIAL_DATA_VARIABLE_INVALID"),
        ({"account": "x" * MAX_VARIABLE_BYTES}, "SERIAL_DATA_VARIABLE_LIMIT"),
        (["private-marker"], "SERIAL_DATA_VARIABLE_INVALID"),
    ],
)
def test_invalid_row_values_are_rejected_before_first_request(data_plan, row, code):
    make, _, _ = data_plan
    plan, _, _ = make()
    with pytest.raises(PreparationError, match="^" + code + "$") as error:
        SerialTransaction.from_plan(plan, data_values=row)
    assert "private-marker" not in str(error.value)


def test_offline_preparation_uses_only_explicit_data_columns(data_plan):
    make, _, _ = data_plan
    plan, _, _ = make()
    with pytest.raises(PreparationError, match="SERIAL_DATA_VARIABLE_MISSING"):
        prepare_next_serial_step(plan.snapshot, ())
    step = prepare_next_serial_step(
        plan.snapshot, (), data_values={"account": "offline/a", "other": "hidden"}
    )
    assert prepare_serial_http_request(step).url.endswith("account=offline%2Fa")


@pytest.mark.parametrize(
    "first",
    [
        {"variables": {"account": "${txn.token}"}},
        {"query_bindings": {}},
        {"query_bindings": {"other": "account"}},
    ],
)
def test_data_bindings_cannot_shadow_transaction_parameters_or_drop_fixed_targets(data_plan, first):
    make, _, _ = data_plan
    with pytest.raises(ValidationError):
        make(first=first)


def test_data_declarations_are_versioned_and_empty_defaults_keep_old_snapshot_bytes(data_plan):
    make, scenarios, _ = data_plan
    old, saved, draft = make(data=False)
    before = old.snapshot.model_dump_json()
    empty = draft.model_dump(mode="json")
    empty["steps"][0]["data_variables"] = {}
    assert (
        scenarios.save(
            "p1", "chain", 1, SerialHttpScenarioDraft.model_validate(empty)
        ).content_sha256
        == saved.content_sha256
    )
    new, _, _ = make(version=2)
    assert new.authorization("p1", "SIT").plan_sha256 != old.authorization("p1", "SIT").plan_sha256
    assert scenarios.snapshot("p1", "chain", 1, saved.content_sha256).model_dump_json() == before
    assert new.snapshot.payload.steps[0].data_variables == {"account": "account"}


def test_private_process_accepts_full_plan_with_scoped_row_values(data_plan, tmp_path):
    make, _, _ = data_plan
    plan, _, _ = make()
    first = {
        "plan": plan.model_dump(mode="json"),
        "data": {"account": "private-runtime-row", "unused": "private-unused-row"},
    }
    frames = [
        canonical(first),
        '{"operation":"prepare"}',
        canonical(
            {
                "operation": "observe",
                "succeeded": True,
                "status_code": 200,
                "body_b64": base64.b64encode(b'{"token":"a"}').decode(),
            }
        ),
        '{"operation":"prepare"}',
    ]
    result = subprocess.run(
        [sys.executable, "-I", "-m", "pts_platform.serial_runtime"],
        input="\n".join(frames) + "\n",
        capture_output=True,
        text=True,
        cwd=tmp_path,
        timeout=5,
    )
    assert result.returncode == 0 and result.stderr == ""
    lines = [json.loads(line) for line in result.stdout.splitlines()]
    assert lines[1]["url"].endswith("account=private-runtime-row")
    assert lines[1]["step"]["plan_sha256"] == plan.authorization("p1", "SIT").plan_sha256
    assert "private-unused-row" not in result.stdout


@pytest.mark.parametrize("column", ["bad name", "nested.path", "", "a" * 129, "\ud800"])
def test_data_column_names_match_fixed_dataset_column_syntax(data_plan, column):
    make, _, _ = data_plan
    with pytest.raises(ValidationError):
        make(column=column)
