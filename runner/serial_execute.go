package nativeexecutor

import (
	"context"
	"encoding/json"
	"errors"
	"net/netip"
	"sync/atomic"

	"github.com/chkch/PTS/runner/runnerpb"
)

var errSerialExecution = errors.New("serial execution stopped before a trusted completion")

type serialExecutionHooks struct {
	authorize func(context.Context, *runnerpb.SerialStepIdentity) error
	confirm   func(context.Context, *runnerpb.SerialStepIdentity, bool) (*runnerpb.SerialProgress, error)
	secrets   func(context.Context, *runnerpb.SerialStepIdentity, []runtimeSecretReference) ([]runtimeSecretValue, error)
	observe   func(httpSample) error
	lookup    func(context.Context, string, string) ([]netip.Addr, error)
}
type serialExecutionResult struct {
	Transactions       int64 `json:"transactions"`
	FailedTransactions int64 `json:"failed_transactions"`
	Steps              int64 `json:"steps"`
}

// executeSerialRows is private until a durable Supervisor claim owns the command.
// Rows must come from prepareSerialInput; their private data buffers are consumed.
// No target request is ever retried here.
func executeSerialRows(ctx context.Context, command *runnerpb.RunnerCommand, python string, rows []serialInputRow,
	targets map[string][]netip.AddrPort, hooks serialExecutionHooks) (serialExecutionResult, error) {
	var result serialExecutionResult
	defer func() {
		for _, row := range rows {
			clear(row.Data)
		}
	}()
	if hooks.authorize == nil || hooks.confirm == nil || hooks.observe == nil || command.GetSerialPlan() == nil || command.GetFormalPlan() != nil {
		return result, ErrInvalid
	}
	err := handleDatasetCommand(ctx, command, func(bounded context.Context, command *runnerpb.RunnerCommand) error {
		input := command.GetDatasetInput()
		if len(rows) < 1 || len(rows) > maxPlanRows || int64(len(rows)) != input.GetEndRow()-input.GetStartRow() {
			return ErrInvalid
		}
		var revision int64
		for ordinal, row := range rows {
			if bounded.Err() != nil || row.RowIndex != input.GetStartRow()+int64(ordinal) {
				return errSerialExecution
			}
			next, err := executeSerialRow(bounded, command, python, row, targets, hooks, revision, &result)
			if err != nil {
				return err
			}
			revision = next
		}
		return nil
	})
	return result, err
}

func executeSerialRow(ctx context.Context, command *runnerpb.RunnerCommand, python string, row serialInputRow,
	targets map[string][]netip.AddrPort, hooks serialExecutionHooks, revision int64, result *serialExecutionResult) (int64, error) {
	initial, err := json.Marshal(map[string]json.RawMessage{"plan": command.GetSerialPlan().GetPlanJson(), "data": row.Data})
	if err != nil {
		return revision, errSerialExecution
	}
	session, err := newSerialSession(ctx, python, initial, command.GetSerialPlan().GetPlanSha256())
	clear(initial)
	if err != nil {
		return revision, errSerialExecution
	}
	defer session.close()
	for {
		request, err := session.next()
		if err != nil || request == nil {
			return revision, errSerialExecution
		}
		number := request.identity.GetStepNumber()
		position, stepRevision := row.RowIndex, revision
		request.identity.RowIndex = &position
		request.identity.Revision = &stepRevision
		identity := request.identity
		origin := request.row.request.URL.Scheme + "://" + request.row.request.URL.Host
		var denied atomic.Bool
		target, err := NewTargetClient(origin, targets[origin], func(call context.Context) error {
			err := hooks.authorize(call, identity)
			if err != nil {
				denied.Store(true)
			}
			return err
		})
		if err != nil {
			return revision, errSerialExecution
		}
		target.scope = ctx
		if hooks.lookup != nil {
			target.lookup = hooks.lookup
		}
		target.resolveSecrets = func(call context.Context, refs []runtimeSecretReference) ([]runtimeSecretValue, error) {
			if hooks.secrets == nil {
				denied.Store(true)
				return nil, errSerialExecution
			}
			values, err := hooks.secrets(call, identity, refs)
			if err != nil {
				denied.Store(true)
			}
			return values, err
		}
		sample, executionErr := request.execute(target)
		// Stable step slot; failed transactions may leave later slots unoccupied.
		sample.Index = (row.RowIndex-command.GetDatasetInput().GetStartRow())*int64(session.count) + int64(number) - 1
		if !validSample(&sample) || hooks.observe(sample) != nil {
			return revision, errSerialExecution
		}
		result.Steps++
		if denied.Load() || ctx.Err() != nil {
			return revision, errSerialExecution
		}
		succeeded := executionErr == nil
		progress, err := hooks.confirm(ctx, identity, succeeded)
		if err != nil || progress == nil {
			return revision, errSerialExecution
		}
		nextRow, nextStep := row.RowIndex, number+1
		failed := result.FailedTransactions
		finishedRow := !succeeded || int(number) == session.count
		if finishedRow {
			nextRow++
			nextStep = 1
		}
		if !succeeded {
			failed++
		}
		complete := nextRow == command.GetDatasetInput().GetEndRow()
		if progress.GetRowIndex() != nextRow || progress.GetStepNumber() != nextStep || progress.GetRevision() != revision+1 ||
			progress.GetFailedTransactions() != failed || progress.GetComplete() != complete {
			return revision, errSerialExecution
		}
		revision++
		if finishedRow {
			result.Transactions++
			result.FailedTransactions = failed
			return revision, nil
		}
	}
}
