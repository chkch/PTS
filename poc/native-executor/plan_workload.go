package nativeexecutor

import (
	"context"
	"net/netip"

	"github.com/chkch/PTS/poc/native-executor/runnerpb"
)

// FollowPreparedPlans runs pinned plans and reconciles local stop evidence.
// Supply a NewSupervised executor with the matching lease-supervisor binary.
// Reuse the executor and its execution root when connecting a new session.
func (g *RunnerGateway) FollowPreparedPlans(
	ctx context.Context, local *Executor, registration *runnerpb.RegisterRequest,
	targets map[string][]netip.AddrPort, preparer *PlanPreparer,
) error {
	if local == nil || local.supervisorPath == "" || preparer == nil || preparer.python == "" {
		return ErrInvalid
	}
	return g.FollowPlanCommands(ctx, local, registration, targets,
		func(ctx context.Context, command *runnerpb.RunnerCommand, target *TargetClient) error {
			if g.lookup != nil {
				target.lookup = g.lookup
			}
			return local.runPreparedPlan(ctx, command, target, preparer)
		})
}

func (e *Executor) runPreparedPlan(
	ctx context.Context, command *runnerpb.RunnerCommand, target *TargetClient, preparer *PlanPreparer,
) error {
	lease := command.GetLease()
	token := uint64(lease.GetFencingToken())
	id := leaseRunID(token)
	work, cancel := context.WithCancel(ctx)
	defer cancel()
	r := &run{
		status: Status{RunID: id, State: Running, FencingToken: token,
			Revision: uint64(lease.GetRevision()), LeaseDeadline: lease.GetExpiresAt().AsTime(),
			ExitCode: -1},
		cancelPlan: cancel,
		done:       make(chan struct{}),
	}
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

	state, exhaustion := e.supervisePreparedPlan(work, command, target, preparer)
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
	// An execution failure is terminal local evidence, and the receipt
	// still acknowledges delivery of this command.
	return nil
}

func executePreparedPlan(
	ctx context.Context, command *runnerpb.RunnerCommand, target *TargetClient, preparer *PlanPreparer,
) (State, string) {
	batch, err := preparer.Prepare(ctx, command)
	if err != nil {
		return Failed, ""
	}
	for _, row := range batch.Rows {
		if ctx.Err() != nil {
			return Stopped, ""
		}
		response, err := row.Do(ctx, target)
		if err != nil {
			return Failed, ""
		}
		if err := response.Body.Close(); err != nil || response.StatusCode < 200 || response.StatusCode >= 300 {
			return Failed, ""
		}
	}
	return Completed, batch.Exhaustion
}
