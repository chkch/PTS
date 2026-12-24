"""Transaction-local real-response binding is finite, ephemeral and fail-closed."""

import base64
import json
import subprocess
import sys

import pytest
from pts_platform.http_spec.assets import HttpDraftVersionStore
from pts_platform.http_spec.draft import HttpRequestDraft
from pts_platform.http_spec.models import canonical, checksum
from pts_platform.http_spec.runtime import PreparationError
from pts_platform.http_spec.scenarios import (
    SerialHttpScenarioSnapshot,
    SerialHttpScenarioSnapshotPayload,
    SerialHttpStepResponse,
)
from pts_platform.serial_runtime import (
    DEFERRED_SECRET,
    MAX_RESPONSE_BYTES,
    MAX_TRANSACTION_RESPONSE_BYTES,
    MAX_VARIABLE_BYTES,
    SerialTransaction,
)
from pts_platform.version_storage import SQLiteVersionRows, VersionTable


@pytest.fixture
def serial_snapshot(tmp_path):
    path = tmp_path / "versions.sqlite"
    drafts = HttpDraftVersionStore(
        SQLiteVersionRows(path, VersionTable.HTTP_DRAFT),
        SQLiteVersionRows(path, VersionTable.HTTP_PUBLICATION),
    )
    snapshots = []
    for name, query in (("login", []), ("orders", [{"name": "id", "value": "fixed"}])):
        draft = HttpRequestDraft.model_validate(
            {
                "spec": {
                    "project_id": "p1",
                    "request_id": name,
                    "path": "/" + name,
                    "query": query,
                },
                "config": {"base_url": "https://example.test"},
            }
        )
        saved = drafts.save("p1", name, 1, draft)
        drafts.publish("p1", name, 1, saved.content_sha256)
        snapshots.append(drafts.snapshot_published("p1", name, 1, saved.content_sha256))

    def make(*, count=2, first=None, last=None, first_config=None, last_config=None):
        selected = snapshots.copy()
        for index, override in enumerate((first_config, last_config)):
            if override is not None:
                name = ("login", "orders")[index]
                draft = HttpRequestDraft.model_validate(
                    {
                        "spec": snapshots[index].payload.spec.model_dump(mode="json"),
                        "config": {"base_url": "https://example.test"} | override,
                    }
                )
                saved = drafts.save("p1", name, 2, draft)
                drafts.publish("p1", name, 2, saved.content_sha256)
                selected[index] = drafts.snapshot_published("p1", name, 2, saved.content_sha256)
        first_step = {
            "snapshot": selected[0].model_dump(mode="json"),
            "on_failure": "stop_transaction",
            "extract": {"token": "$.token"},
        }
        last_step = {
            "snapshot": selected[1].model_dump(mode="json"),
            "on_failure": "stop_transaction",
            "variables": {"id": "${txn.token}"},
            "query_bindings": {"id": "id"},
            "body_assertion": {"path": "$.ok", "equals": True},
        }
        first_step.update(first or {})
        last_step.update(last or {})
        payload = {
            "project_id": "p1",
            "scenario_id": "checkout",
            "version": 1,
            "content_sha256": "d" * 64,
            "mode": "serial",
            "steps": [first_step] * (count - 1) + [last_step],
        }
        payload = SerialHttpScenarioSnapshotPayload.model_validate(payload).model_dump(mode="json")
        return SerialHttpScenarioSnapshot.model_validate(
            {"payload": payload, "digest": checksum(payload)}
        )

    return make


def outcome(body=b'{"token":"runtime-value","ignored":"never-forward"}', status=200, success=True):
    return SerialHttpStepResponse(success, body, status)


@pytest.mark.parametrize(
    "value,encoded",
    [
        (0, "0"),
        (False, "false"),
        ("", ""),
        ("a/b ?#", "a%2Fb+%3F%23"),
        ("${env.secret}", "%24%7Benv.secret%7D"),
    ],
)
def test_transaction_binds_only_extracted_scalar_and_clears_on_completion(
    serial_snapshot, value, encoded
):
    frozen = serial_snapshot()
    before = frozen.model_dump_json()
    transaction = SerialTransaction(frozen)
    first = transaction.prepare()
    assert first.step_number == 1
    transaction.observe(outcome(json.dumps({"token": value, "ignored": "never-forward"}).encode()))
    second = transaction.prepare()
    assert second.step_number == 2 and second.plan_sha256 == first.plan_sha256
    assert second.request.url == "https://example.test/orders?id=" + encoded
    assert "never-forward" not in str(second.private_payload())
    assert "runtime-value" not in repr(second)
    transaction.observe(outcome(b'{"ok":true}'))
    assert transaction._variables == {} and transaction.prepare() is None
    assert frozen.model_dump_json() == before
    with pytest.raises(PreparationError, match="SERIAL_TRANSACTION_CLOSED"):
        transaction.prepare()


@pytest.mark.parametrize(
    "body,status,success,code",
    [
        (b'{"token":"private-marker"}', 500, True, "SERIAL_STEP_FAILED"),
        (b'{"token":"private-marker"}', 200, False, "SERIAL_STEP_FAILED"),
        (b'{"token":null}', 200, True, "SERIAL_VARIABLE_MISSING"),
        (b'{"token":"x","token":"private-marker"}', 200, True, "SERIAL_EXTRACT_BODY_INVALID"),
        (b"private-marker", 200, True, "SERIAL_EXTRACT_BODY_INVALID"),
        (b"\xffprivate-marker", 200, True, "SERIAL_EXTRACT_BODY_INVALID"),
        (b'{"token":"private-marker"}', True, True, "SERIAL_STEP_FAILED"),
    ],
)
def test_failed_response_clears_transaction_and_blocks_every_later_step(
    serial_snapshot, body, status, success, code
):
    transaction = SerialTransaction(serial_snapshot())
    transaction.prepare()
    with pytest.raises(PreparationError, match="^" + code + "$") as error:
        transaction.observe(outcome(body, status, success))
    assert "private-marker" not in str(error.value)
    assert transaction._variables == {}
    with pytest.raises(PreparationError, match="SERIAL_TRANSACTION_CLOSED"):
        transaction.prepare()


def test_last_step_assertion_is_required_and_transaction_values_never_cross_instances(
    serial_snapshot,
):
    frozen = serial_snapshot()
    transaction = SerialTransaction(frozen)
    transaction.prepare()
    transaction.observe(outcome())
    transaction.prepare()
    with pytest.raises(PreparationError, match="SERIAL_STEP_FAILED"):
        transaction.observe(outcome(b'{"ok":false,"token":"private-marker"}'))
    assert transaction._variables == {}
    another = SerialTransaction(frozen)
    assert another._variables == {} and another.prepare().step_number == 1


@pytest.mark.parametrize("operation", ["observe-first", "prepare-twice"])
def test_runtime_never_schedules_a_step_twice_before_its_response(serial_snapshot, operation):
    transaction = SerialTransaction(serial_snapshot())
    with pytest.raises(PreparationError, match="SERIAL_(REQUEST|RESPONSE)_REQUIRED"):
        if operation == "observe-first":
            transaction.observe(outcome())
        else:
            transaction.prepare()
            transaction.prepare()
    assert transaction._variables == {}
    with pytest.raises(PreparationError, match="SERIAL_TRANSACTION_CLOSED"):
        transaction.prepare()


def test_explicit_status_assertion_can_accept_expected_non_2xx(serial_snapshot):
    transaction = SerialTransaction(serial_snapshot(first={"expected_status": 404}))
    transaction.prepare()
    transaction.observe(outcome(status=404))
    assert transaction.prepare().step_number == 2


@pytest.mark.parametrize("kind", ["body", "total", "variables", "nonscalar"])
def test_actual_response_and_retained_variable_budgets_are_enforced(serial_snapshot, kind):
    transaction = SerialTransaction(serial_snapshot(count=6 if kind == "total" else 2))
    transaction.prepare()
    if kind == "body":
        body = b"x" * (MAX_RESPONSE_BYTES + 1)
        code = "SERIAL_RESPONSE_LIMIT"
    elif kind == "variables":
        body = json.dumps({"token": "x" * MAX_VARIABLE_BYTES}).encode()
        code = "SERIAL_VARIABLE_LIMIT"
    elif kind == "total":
        body = b'{"token":0,"ignore":"' + b"x" * (MAX_RESPONSE_BYTES - 23) + b'"}'
        assert len(body) <= MAX_RESPONSE_BYTES
        for _ in range(MAX_TRANSACTION_RESPONSE_BYTES // len(body)):
            transaction.observe(outcome(body))
            transaction.prepare()
        code = "SERIAL_RESPONSE_LIMIT"
    else:
        body = b'{"token":{"nested":"private-marker"}}'
        transaction.observe(outcome(body))
        with pytest.raises(PreparationError, match="VARIABLE_TYPE"):
            transaction.prepare()
        assert transaction._variables == {}
        return
    with pytest.raises(PreparationError, match=code):
        transaction.observe(outcome(body))
    assert transaction._variables == {}


def test_nested_input_mutation_cannot_change_runtime_step_bindings(serial_snapshot):
    frozen = serial_snapshot()
    transaction = SerialTransaction(frozen)
    frozen.payload.steps[0].extract.clear()
    transaction.prepare()
    transaction.observe(outcome(b'{"token":"a/b"}'))
    assert transaction.prepare().request.url.endswith("id=a%2Fb")


def test_private_protocol_does_not_echo_bad_frames_or_response_values(serial_snapshot, tmp_path):
    frames = [
        canonical(serial_snapshot().model_dump(mode="json")),
        '{"operation":"prepare"}',
        canonical(
            {
                "operation": "observe",
                "succeeded": True,
                "status_code": 200,
                "body_b64": base64.b64encode(b"private-marker").decode(),
            }
        ),
    ]
    result = subprocess.run(
        [sys.executable, "-I", "-m", "pts_platform.serial_runtime"],
        input="\n".join(frames) + "\n",
        capture_output=True,
        text=True,
        cwd=tmp_path,
        timeout=5,
    )
    assert result.returncode == 1 and result.stderr == ""
    assert "private-marker" not in result.stdout
    assert json.loads(result.stdout.splitlines()[-1]) == {
        "status": "error",
        "code": "SERIAL_EXTRACT_BODY_INVALID",
    }


def test_runtime_keeps_secret_values_out_of_prepared_pipe_metadata(serial_snapshot):
    ref = {"secret_id": "runtime-key", "version": 1}
    frozen = serial_snapshot(first_config={"headers": [{"name": "Authorization", "value": ref}]})
    step = SerialTransaction(frozen).prepare()
    assert dict(step.request.headers)["authorization"] == DEFERRED_SECRET
    assert step.secret_headers == ({"name": "authorization", "ref": ref, "prefix": ""},)


def test_offline_synthetic_bearer_has_no_production_runtime_path(serial_snapshot):
    frozen = serial_snapshot(
        last={"synthetic_bearer_parameter": "id", "query_bindings": {}},
        last_config={"base_url": "https://example.invalid"},
    )
    with pytest.raises(PreparationError, match="SERIAL_RUNTIME_PLAN_INVALID"):
        SerialTransaction(frozen)


def test_unsupported_extractor_is_rejected_before_preparing_first_request(serial_snapshot):
    frozen = serial_snapshot(first={"extract": {"token": "$.items[0]"}})
    with pytest.raises(PreparationError, match="SERIAL_RUNTIME_PLAN_INVALID"):
        SerialTransaction(frozen)


def test_private_protocol_success_binds_response_without_outputting_its_other_values(
    serial_snapshot, tmp_path
):
    frames = [canonical(serial_snapshot().model_dump(mode="json"))]
    for body in (b'{"token":"a/b","ignored":"private-unmapped-marker"}', b'{"ok":true}'):
        frames.extend(
            [
                '{"operation":"prepare"}',
                canonical(
                    {
                        "operation": "observe",
                        "succeeded": True,
                        "status_code": 200,
                        "body_b64": base64.b64encode(body).decode(),
                    }
                ),
            ]
        )
    frames.append('{"operation":"prepare"}')
    result = subprocess.run(
        [sys.executable, "-I", "-m", "pts_platform.serial_runtime"],
        input="\n".join(frames) + "\n",
        capture_output=True,
        text=True,
        cwd=tmp_path,
        timeout=5,
    )
    assert result.returncode == 0 and result.stderr == ""
    output = [json.loads(line) for line in result.stdout.splitlines()]
    assert [line["status"] for line in output] == [
        "ready",
        "prepared",
        "observed",
        "prepared",
        "observed",
        "complete",
    ]
    assert output[3]["url"] == "https://example.test/orders?id=a%2Fb"
    assert "private-unmapped-marker" not in result.stdout
