"""Serial identity bytes are included in the finite control-message budget."""

import pytest
import test_serial_runtime as runtime_tests
from pts_platform.datasets.native_plan import validate_finite_http_snapshot
from pts_platform.http_spec.runtime import PreparationError
from pts_platform.serial_runtime import SerialTransaction

serial_snapshot = runtime_tests.serial_snapshot


@pytest.mark.parametrize("size", [125, 126])
def test_serial_control_budget_counts_full_position_identity(serial_snapshot, size):
    headers = [
        {
            "name": f"x-key-{i}",
            "value": {"secret_id": "🧪" * (size - 2) + str(i).zfill(2), "version": 1},
        }
        for i in range(32)
    ]
    snapshot = serial_snapshot(first_config={"headers": headers})
    first = snapshot.payload.steps[0].snapshot
    validate_finite_http_snapshot(first, secret_refs=True)  # Old request fits in both cases.
    if size == 126:
        with pytest.raises(ValueError, match="control limit"):
            validate_finite_http_snapshot(first, secret_refs=True, serial_step=True)
        with pytest.raises(PreparationError, match="SERIAL_RUNTIME_PLAN_INVALID"):
            SerialTransaction(snapshot)
    else:
        validate_finite_http_snapshot(first, secret_refs=True, serial_step=True)
        SerialTransaction(snapshot).close()
