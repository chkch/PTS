"""Bounded, ephemeral serial transaction state for the supervised Runner's private pipe."""

import base64
import binascii
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from pts_platform.datasets.native_plan import validate_finite_http_snapshot
from pts_platform.http_spec.models import canonical, checksum, strict_json
from pts_platform.http_spec.runtime import (
    PreparationError,
    RuntimeRequest,
    runtime_secret_headers,
)
from pts_platform.http_spec.scenarios import (
    _OBJECT_SELECTOR,
    PreparedSerialHttpStep,
    SerialHttpScenarioSnapshot,
    SerialHttpStepResponse,
    prepare_serial_http_request,
    serial_bearer_value,
    serial_response_variables,
)
from pts_platform.leases.plan import SerialDatasetExecutionPlan

MAX_SNAPSHOT_BYTES = 256 * 1024
MAX_RESPONSE_BYTES = 1024 * 1024
MAX_TRANSACTION_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_VARIABLE_BYTES = 64 * 1024
MAX_PREPARED_BYTES = 256 * 1024
MAX_FRAME_BYTES = 2 * 1024 * 1024
# Allow JSON escaping overhead; canonical plan/data limits remain independent.
MAX_INITIAL_BYTES = MAX_FRAME_BYTES
DEFERRED_SECRET = "pts-deferred-runtime-secret"


@dataclass(frozen=True)
class SerialRuntimeStep:
    plan_sha256: str
    step_number: int
    step_sha256: str
    request: RuntimeRequest = field(repr=False)
    secret_headers: tuple[dict, ...] = field(repr=False)

    def private_payload(self) -> dict:
        """Only for the inherited private pipe, never a log or durable command."""
        request = self.request
        return {
            "step": {
                "plan_sha256": self.plan_sha256,
                "step_number": self.step_number,
                "step_sha256": self.step_sha256,
            },
            "method": request.method,
            "url": request.url,
            "headers": dict(request.headers),
            "body": request.body.decode() if request.body is not None else None,
            "connect_timeout_ms": request.connect_timeout_ms,
            "request_timeout_ms": request.request_timeout_ms,
            "secret_headers": self.secret_headers,
        }


class SerialTransaction:
    """One transaction; retain extracted variables, never completed response bodies."""

    def __init__(self, snapshot: SerialHttpScenarioSnapshot, *, data_values: Mapping | None = None):
        try:
            data = snapshot.model_dump(mode="json")
            if len(canonical(data).encode()) > MAX_SNAPSHOT_BYTES:
                raise ValueError
            # Copy and revalidate to protect against externally mutable nested mappings.
            self._snapshot = SerialHttpScenarioSnapshot.model_validate(data)
            for step in self._snapshot.payload.steps:
                if step.synthetic_bearer_parameter is not None or any(
                    _OBJECT_SELECTOR.fullmatch(selector) is None
                    for selector in step.extract.values()
                ):
                    raise ValueError
                validate_finite_http_snapshot(step.snapshot, secret_refs=True, serial_step=True)
        except (ValueError, TypeError, RecursionError):
            raise PreparationError("SERIAL_RUNTIME_PLAN_INVALID") from None
        self.plan_sha256 = checksum(data)
        try:
            if data_values is not None and not isinstance(data_values, Mapping):
                raise PreparationError("SERIAL_DATA_VARIABLE_INVALID")
            supplied = {} if data_values is None else dict(data_values)
            if any(type(key) is not str for key in supplied) or (
                len(canonical(supplied).encode()) > MAX_VARIABLE_BYTES
            ):
                raise PreparationError("SERIAL_DATA_VARIABLE_LIMIT")
            copied = strict_json(canonical(supplied))
            needed = {
                column
                for step in self._snapshot.payload.steps
                for column in step.data_variables.values()
            }
            if not needed.issubset(copied) or any(copied[key] is None for key in needed):
                raise PreparationError("SERIAL_DATA_VARIABLE_MISSING")
            if any(type(copied[key]) not in (str, bool, int, float) for key in needed):
                raise PreparationError("VARIABLE_TYPE")
            self._data = {key: copied[key] for key in needed}
            for step in self._snapshot.payload.steps:
                if step.runtime_bearer_parameter in step.data_variables:
                    serial_bearer_value(
                        self._data[step.data_variables[step.runtime_bearer_parameter]]
                    )
        except (ValueError, TypeError, RecursionError) as error:
            if isinstance(error, PreparationError):
                raise
            raise PreparationError("SERIAL_DATA_VARIABLE_INVALID") from None
        self._variables = {}
        self._position = 0
        self._pending = False
        self._closed = False
        self._response_bytes = 0

    @classmethod
    def from_plan(cls, plan: SerialDatasetExecutionPlan, *, data_values: Mapping | None = None):
        """Bind private step identities to the complete validated execution input."""
        try:
            verified = SerialDatasetExecutionPlan.model_validate(plan.model_dump(mode="json"))
            if len(canonical(verified.model_dump(mode="json")).encode()) > MAX_SNAPSHOT_BYTES:
                raise ValueError
            transaction = cls(verified.snapshot, data_values=data_values)
            transaction.plan_sha256 = checksum(verified.model_dump(mode="json"))
            return transaction
        except PreparationError:
            raise
        except (ValueError, TypeError, RecursionError):
            raise PreparationError("SERIAL_RUNTIME_PLAN_INVALID") from None

    def close(self):
        self._variables.clear()
        self._data.clear()
        self._pending = False
        self._closed = True

    def _require_active(self):
        if self._closed:
            raise PreparationError("SERIAL_TRANSACTION_CLOSED")

    def prepare(self) -> SerialRuntimeStep | None:
        self._require_active()
        try:
            if self._pending:
                raise PreparationError("SERIAL_RESPONSE_REQUIRED")
            if self._position == len(self._snapshot.payload.steps):
                self.close()
                return None
            step = self._snapshot.payload.steps[self._position]
            parameters = {
                name: self._variables[reference[len("${txn.") : -1]]
                for name, reference in step.variables.items()
            }
            parameters.update(
                {name: self._data[column] for name, column in step.data_variables.items()}
            )
            prepared = PreparedSerialHttpStep(
                step.snapshot,
                parameters,
                MappingProxyType(step.query_bindings),
                MappingProxyType(step.body_bindings),
                runtime_bearer_parameter=step.runtime_bearer_parameter,
            )
            request = prepare_serial_http_request(
                prepared,
                secret_resolver=lambda *_: DEFERRED_SECRET,
            )
            result = SerialRuntimeStep(
                self.plan_sha256,
                self._position + 1,
                checksum(step.model_dump(mode="json")),
                request,
                tuple(
                    {"name": name, "ref": ref.model_dump(mode="json"), "prefix": prefix}
                    for name, ref, prefix in runtime_secret_headers(step.snapshot)
                ),
            )
            if len(canonical(result.private_payload()).encode()) > MAX_PREPARED_BYTES:
                raise PreparationError("SERIAL_REQUEST_LIMIT")
            self._pending = True
            return result
        except (KeyError, ValueError, TypeError, RecursionError) as error:
            self.close()
            if isinstance(error, PreparationError):
                raise
            raise PreparationError("SERIAL_REQUEST_INVALID") from None

    def observe(self, response: SerialHttpStepResponse) -> None:
        self._require_active()
        try:
            if not self._pending:
                raise PreparationError("SERIAL_REQUEST_REQUIRED")
            if type(response.succeeded) is not bool or (
                response.body is not None and type(response.body) is not bytes
            ):
                raise PreparationError("SERIAL_RESPONSE_INVALID")
            size = len(response.body or b"")
            if size > MAX_RESPONSE_BYTES or (
                self._response_bytes + size > MAX_TRANSACTION_RESPONSE_BYTES
            ):
                raise PreparationError("SERIAL_RESPONSE_LIMIT")
            self._response_bytes += size
            step = self._snapshot.payload.steps[self._position]
            status = response.status_code
            if (
                type(status) is not int
                or not 100 <= status <= 599
                or (step.expected_status is None and not 200 <= status < 300)
            ):
                raise PreparationError("SERIAL_STEP_FAILED")
            extracted = serial_response_variables(step, response)
            variables = self._variables | extracted
            if len(canonical({"txn": variables, "data": self._data}).encode()) > MAX_VARIABLE_BYTES:
                raise PreparationError("SERIAL_VARIABLE_LIMIT")
            self._variables = variables
            self._position += 1
            self._pending = False
            if self._position == len(self._snapshot.payload.steps):
                # Completion retains no transaction values, even before caller closes its pipe.
                self._variables.clear()
                self._data.clear()
        except (ValueError, TypeError, RecursionError) as error:
            self.close()
            if isinstance(error, PreparationError):
                raise
            raise PreparationError("SERIAL_RESPONSE_INVALID") from None


def main() -> int:
    transaction = None
    try:
        first = sys.stdin.buffer.readline(MAX_INITIAL_BYTES + 2)
        if not first.endswith(b"\n") or len(first) > MAX_INITIAL_BYTES + 1:
            raise PreparationError("SERIAL_RUNTIME_PLAN_INVALID")
        data = strict_json(first)
        if isinstance(data, dict) and data.keys() == {"plan", "data"}:
            transaction = SerialTransaction.from_plan(
                SerialDatasetExecutionPlan.model_validate(data["plan"]), data_values=data["data"]
            )
        elif isinstance(data, dict) and data.get("kind") == "serial":
            transaction = SerialTransaction.from_plan(
                SerialDatasetExecutionPlan.model_validate(data)
            )
        else:
            transaction = SerialTransaction(SerialHttpScenarioSnapshot.model_validate(data))
        # Keep only the transaction's selected values, not the complete input frame.
        data = None
        first = b""
        print('{"status":"ready"}', flush=True)
        while True:
            raw = sys.stdin.buffer.readline(MAX_FRAME_BYTES + 2)
            if not raw:
                return 0
            if not raw.endswith(b"\n") or len(raw) > MAX_FRAME_BYTES + 1:
                raise PreparationError("SERIAL_FRAME_LIMIT")
            frame = strict_json(raw)
            if not isinstance(frame, dict):
                raise PreparationError("SERIAL_FRAME_INVALID")
            operation = frame.get("operation")
            if operation == "prepare" and frame.keys() == {"operation"}:
                step = transaction.prepare()
                print(
                    canonical({"status": "prepared", **step.private_payload()})
                    if step
                    else '{"status":"complete"}',
                    flush=True,
                )
                step = None
            elif operation == "observe" and frame.keys() == {
                "operation",
                "succeeded",
                "status_code",
                "body_b64",
            }:
                try:
                    body = base64.b64decode(frame["body_b64"], validate=True)
                except (ValueError, TypeError, binascii.Error):
                    raise PreparationError("SERIAL_RESPONSE_INVALID") from None
                transaction.observe(
                    SerialHttpStepResponse(
                        succeeded=frame["succeeded"],
                        body=body,
                        status_code=frame["status_code"],
                    )
                )
                body = None
                print('{"status":"observed"}', flush=True)
            elif operation == "close" and frame.keys() == {"operation"}:
                return 0
            else:
                raise PreparationError("SERIAL_FRAME_INVALID")
            frame.clear()
            raw = b""
    except PreparationError as error:
        print(canonical({"status": "error", "code": str(error)}), flush=True)
        return 1
    except Exception:
        # Never serialize Pydantic validation errors, frames, responses or bound values.
        print('{"status":"error","code":"SERIAL_RUNTIME_INVALID"}', flush=True)
        return 1
    finally:
        if transaction is not None:
            transaction.close()


if __name__ == "__main__":
    raise SystemExit(main())
