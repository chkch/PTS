package nativeexecutor

import (
	"context"
	"net/netip"

	"github.com/chkch/PTS/runner/runnerpb"
)

func (e *Executor) runSerialPreparedPlan(ctx context.Context, command *runnerpb.RunnerCommand, preparer *PlanPreparer,
	targets map[string][]netip.AddrPort, hooks serialExecutionHooks) error {
	if e == nil || e.supervisorPath == "" || preparer == nil || hooks.authorize == nil || hooks.confirm == nil || len(targets) == 0 {
		return ErrInvalid
	}
	// Unknown prior claims must never create a local terminal/stop confirmation.
	if err := claimSerialCommand(ctx, e.Root(), command); err != nil {
		return err
	}
	lease := command.GetLease()
	token := uint64(lease.GetFencingToken())
	id := leaseRunID(token)
	work, cancel := context.WithCancel(ctx)
	defer cancel()
	r := &run{status: Status{RunID: id, State: Running, FencingToken: token, Revision: uint64(lease.GetRevision()), LeaseDeadline: lease.GetExpiresAt().AsTime(), ExitCode: -1}, cancelPlan: cancel, done: make(chan struct{})}
	e.mu.Lock()
	if e.closed {
		e.mu.Unlock()
		return ErrTerminal
	}
	if _, exists := e.runs[id]; exists {
		e.mu.Unlock()
		return ErrConflict
	}
	e.runs[id] = r
	e.mu.Unlock()
	state, result, samples, executionErr := e.superviseClaimedSerialRows(work, command, preparer, targets, hooks)
	complete := state == Completed && executionErr == nil && result.Transactions == command.GetDatasetInput().GetEndRow()-command.GetDatasetInput().GetStartRow()
	exhaustion := ""
	if complete {
		exhaustion = command.GetDatasetInput().GetReadPolicy().GetExhaustion()
	} else if state == Completed {
		state = Failed
	}
	if err := sealSerialMetrics(command, preparer, samples, result, complete); err != nil {
		state, exhaustion = Failed, ""
	}
	r.mu.Lock()
	switch {
	case r.status.State == Stopped:
	case work.Err() == context.DeadlineExceeded:
		r.status.State = Expired
	case work.Err() != nil:
		r.status.State = Stopped
	default:
		r.status.State = state
		r.status.DatasetExhaustion = exhaustion
	}
	cancel()
	close(r.done)
	r.mu.Unlock()
	// Delivery ACK is independent of task outcome. Physical worker termination
	// and metrics sealing have finished before the local run becomes terminal.
	return nil
}
