"""PostgreSQL serial control: exact progress, one connection permit, idempotent receipts."""

from dataclasses import dataclass, field, replace
from typing import Annotated

from psycopg.types.json import Jsonb
from pydantic import Field, StrictBool, StrictInt

from pts_platform.datasets.models import Contract, Digest
from pts_platform.http_spec.models import checksum
from pts_platform.project_membership import PostgresProjectMembership

from .models import BigCount, LeaseError
from .plan import SerialDatasetExecutionAdmission, StagedSerialDatasetCommand

MAX_SERIAL_ROWS = 20
MAX_SERIAL_PLAN_BYTES = 256 * 1024


class SerialExecutionStep(Contract):
    plan_sha256: Digest
    # Position in the allocated transaction range; no parameter value is transmitted.
    row_index: BigCount
    step_number: Annotated[StrictInt, Field(ge=1, le=100)]
    step_sha256: Digest
    revision: BigCount


class SerialExecutionProgress(Contract):
    row_index: BigCount
    step_number: Annotated[StrictInt, Field(ge=1, le=100)]
    revision: BigCount
    complete: StrictBool
    failed_transactions: BigCount


def _validated_step(step):
    try:
        return SerialExecutionStep.model_validate(step.model_dump(mode="json"))
    except (ValueError, TypeError, AttributeError):
        raise LeaseError("EXECUTION_PLAN_INVALID") from None


@dataclass(frozen=True)
class AuthorizedSerialExecution:
    actor_member_id: str
    command: StagedSerialDatasetCommand = field(repr=False)
    progress: SerialExecutionProgress
    pending: bool
    plan_sha256: str
    step_digests: tuple[str, ...] = field(repr=False)


def _initial(start: int) -> SerialExecutionProgress:
    return SerialExecutionProgress(
        row_index=start, step_number=1, revision=0, complete=False, failed_transactions=0
    )


def _advance(progress, count, end, succeeded):
    next_row = progress.row_index
    next_step = progress.step_number + 1
    if not succeeded or progress.step_number == count:
        next_row += 1
        next_step = 1
    return SerialExecutionProgress(
        row_index=next_row,
        step_number=next_step,
        revision=progress.revision + 1,
        complete=next_row == end,
        failed_transactions=progress.failed_transactions + int(not succeeded),
    )


def _check_step(command, step, progress, plan_sha256, step_digests):
    plan = command.submission.plan
    allocation = command.dataset_input.allocation
    if (
        progress.complete
        or step.plan_sha256 != plan_sha256
        or step.row_index != progress.row_index
        or step.step_number != progress.step_number
        or step.revision != progress.revision
        or not allocation.start_row <= step.row_index < allocation.end_row
        or step.step_number > len(plan.snapshot.payload.steps)
        or step.step_sha256 != step_digests[step.step_number - 1]
    ):
        raise LeaseError("SERIAL_STEP_CONFLICT")


def _progress(conn, command, plan_sha256, step_digests):
    """Reconstruct bounded progress from receipts and reject stored-state corruption."""
    allocation = command.dataset_input.allocation
    count = len(command.submission.plan.snapshot.payload.steps)
    rows = allocation.end_row - allocation.start_row
    if not 1 <= rows <= MAX_SERIAL_ROWS:
        raise LeaseError("EXECUTION_PLAN_INVALID")
    stored = conn.execute(
        "SELECT progress FROM serial_command_progress WHERE command_id=%s FOR UPDATE",
        (command.command_id,),
    ).fetchone()
    if stored is None:
        raise LeaseError("EXECUTION_PLAN_INVALID")
    receipts = conn.execute(
        "SELECT row_index,step_number,revision,identity,connection_authorized,succeeded,progress "
        "FROM serial_step_receipts WHERE command_id=%s ORDER BY revision LIMIT %s",
        (command.command_id, rows * count + 1),
    ).fetchall()
    if len(receipts) > rows * count:
        raise LeaseError("EXECUTION_PLAN_INVALID")
    derived = _initial(allocation.start_row)
    pending = False
    try:
        for receipt in receipts:
            identity = SerialExecutionStep.model_validate(receipt["identity"])
            if pending or (receipt["row_index"], receipt["step_number"], receipt["revision"]) != (
                identity.row_index,
                identity.step_number,
                identity.revision,
            ):
                raise ValueError
            _check_step(command, identity, derived, plan_sha256, step_digests)
            if receipt["succeeded"] is None:
                if not receipt["connection_authorized"] or receipt["progress"] is not None:
                    raise ValueError
                pending = True
            else:
                if receipt["succeeded"] and not receipt["connection_authorized"]:
                    raise ValueError
                derived = _advance(derived, count, allocation.end_row, receipt["succeeded"])
                if receipt["progress"] != derived.model_dump(mode="json"):
                    raise ValueError
        if SerialExecutionProgress.model_validate(stored["progress"]) != derived:
            raise ValueError
    except (ValueError, TypeError, KeyError):
        raise LeaseError("EXECUTION_PLAN_INVALID") from None
    return derived, pending


class SerialProgressLedger:
    """Internal mixin; PostgresLeaseStore supplies transactions and trusted plan checks."""

    def _initialize_serial_progress(self, conn, command_id, start):
        conn.execute(
            "INSERT INTO serial_command_progress (command_id,progress) VALUES (%s,%s) "
            "ON CONFLICT (command_id) DO NOTHING",
            (command_id, Jsonb(_initial(start).model_dump())),
        )

    def _serial_context(self, conn, row):
        from .postgres import _bound_submission, _runner_command

        command = _runner_command(row)
        if command.dataset_input is None:
            raise LeaseError("EXECUTION_PLAN_INVALID")
        try:
            submission, auth = _bound_submission(
                row,
                command.lease.key,
                command.dataset_input.allocation,
                command.dataset_input.read_policy,
            )
        except ValueError as error:
            if isinstance(error, LeaseError):
                raise
            raise LeaseError("EXECUTION_PLAN_INVALID") from None
        if not isinstance(submission, SerialDatasetExecutionAdmission):
            raise LeaseError("EXECUTION_PLAN_INVALID")
        decision = self._execution_decision(conn, row["project_id"], row["actor_member_id"], auth)
        if decision != "authorized":
            raise LeaseError(decision.upper())
        staged = StagedSerialDatasetCommand(**command.model_dump(), submission=submission)
        step_digests = tuple(
            checksum(step.model_dump(mode="json"))
            for step in submission.plan.snapshot.payload.steps
        )
        progress, pending = _progress(conn, staged, auth.plan_sha256, step_digests)
        return AuthorizedSerialExecution(
            row["actor_member_id"], staged, progress, pending, auth.plan_sha256, step_digests
        )

    def _serial_row(self, conn, runner_id, command_id, fencing_token):
        conn.execute("SET LOCAL statement_timeout = '3s'")
        conn.execute("SET LOCAL lock_timeout = '3s'")
        return self._locked_staged_plan(
            conn,
            runner_id,
            command_id,
            fencing_token,
            allow_published=True,
            lock_command=True,
            serial=True,
        )

    def recheck_serial_execution_step(self, runner_id, command_id, fencing_token, *, step):
        """Read-only current-step context, also used before scoped Secret resolution."""
        from .postgres import _require_command_deadline

        step = _validated_step(step)
        with self._connect() as conn:
            row = self._serial_row(conn, runner_id, command_id, fencing_token)
            context = self._serial_context(conn, row)
            _check_step(
                context.command, step, context.progress, context.plan_sha256, context.step_digests
            )
            _require_command_deadline(conn, row)
            return context

    def authorize_serial_execution_step(self, runner_id, command_id, fencing_token, *, step):
        """Atomically permit one connection; a lost permit response never permits a resend."""
        from .postgres import _require_command_deadline

        step = _validated_step(step)
        rejected = None
        with self._connect() as conn:
            row = self._serial_row(conn, runner_id, command_id, fencing_token)
            try:
                context = self._serial_context(conn, row)
                _check_step(
                    context.command,
                    step,
                    context.progress,
                    context.plan_sha256,
                    context.step_digests,
                )
                if context.pending:
                    raise LeaseError("SERIAL_STEP_ALREADY_AUTHORIZED")
                _require_command_deadline(conn, row)
            except (ValueError, TypeError) as error:
                rejected = (
                    error if isinstance(error, LeaseError) else LeaseError("EXECUTION_PLAN_INVALID")
                )
                decision = (
                    rejected.code.lower()
                    if rejected.code in ("PERMISSION_DENIED", "EXECUTION_NOT_APPROVED")
                    else "execution_plan_invalid"
                )
            else:
                conn.execute(
                    "INSERT INTO serial_step_receipts "
                    "(command_id,row_index,step_number,revision,identity,connection_authorized) "
                    "VALUES (%s,%s,%s,%s,%s,true)",
                    (
                        command_id,
                        step.row_index,
                        step.step_number,
                        step.revision,
                        Jsonb(step.model_dump()),
                    ),
                )
                decision = "authorized"
            PostgresProjectMembership.audit_execution(
                conn,
                row["project_id"],
                row["actor_member_id"],
                row["environment"],
                row["plan_sha256"],
                decision,
                "connection",
                fencing_token,
            )
            if rejected is None:
                _require_command_deadline(conn, row)
        if rejected is not None:
            raise rejected
        return replace(context, pending=True)

    def confirm_serial_execution_step(
        self, runner_id, command_id, fencing_token, *, step, succeeded
    ):
        """Exact repeated receipts return the same progress; conflicting outcomes never advance."""
        from .postgres import _require_command_deadline

        if type(succeeded) is not bool:
            raise LeaseError("EXECUTION_PLAN_INVALID")
        step = _validated_step(step)
        with self._connect() as conn:
            row = self._serial_row(conn, runner_id, command_id, fencing_token)
            context = self._serial_context(conn, row)
            receipt = conn.execute(
                "SELECT identity,connection_authorized,succeeded,progress "
                "FROM serial_step_receipts WHERE command_id=%s AND row_index=%s AND step_number=%s",
                (command_id, step.row_index, step.step_number),
            ).fetchone()
            if receipt is not None and receipt["succeeded"] is not None:
                if (
                    receipt["identity"] != step.model_dump(mode="json")
                    or receipt["succeeded"] is not succeeded
                ):
                    raise LeaseError("SERIAL_STEP_CONFLICT")
                _require_command_deadline(conn, row)
                return SerialExecutionProgress.model_validate(receipt["progress"])
            _check_step(
                context.command, step, context.progress, context.plan_sha256, context.step_digests
            )
            if succeeded and not context.pending:
                raise LeaseError("SERIAL_STEP_NOT_AUTHORIZED")
            if receipt is not None and receipt["identity"] != step.model_dump(mode="json"):
                raise LeaseError("SERIAL_STEP_CONFLICT")
            allocation = context.command.dataset_input.allocation
            progress = _advance(
                context.progress,
                len(context.command.submission.plan.snapshot.payload.steps),
                allocation.end_row,
                succeeded,
            )
            _require_command_deadline(conn, row)
            conn.execute(
                "INSERT INTO serial_step_receipts "
                "(command_id,row_index,step_number,revision,identity,"
                "connection_authorized,succeeded,progress) "
                "VALUES (%s,%s,%s,%s,%s,false,%s,%s) "
                "ON CONFLICT (command_id,row_index,step_number) "
                "DO UPDATE SET succeeded=excluded.succeeded,progress=excluded.progress",
                (
                    command_id,
                    step.row_index,
                    step.step_number,
                    step.revision,
                    Jsonb(step.model_dump()),
                    succeeded,
                    Jsonb(progress.model_dump()),
                ),
            )
            conn.execute(
                "UPDATE serial_command_progress SET progress=%s WHERE command_id=%s",
                (Jsonb(progress.model_dump()), command_id),
            )
            _require_command_deadline(conn, row)
            return progress
