package nativeexecutor

import (
	"context"
	"net"
	"net/netip"
	"strconv"

	"github.com/chkch/PTS/runner/runnerpb"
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
	if fixture := g.publishedLoopback; fixture != nil {
		return g.followPublishedLoopback(ctx, local, registration, targets, preparer, *fixture)
	}
	return g.FollowPlanCommands(ctx, local, registration, targets,
		func(ctx context.Context, command *runnerpb.RunnerCommand, target *TargetClient) error {
			if g.lookup != nil {
				target.lookup = g.lookup
			}
			return local.runPreparedPlan(ctx, command, target, preparer)
		})
}

type publishedLoopbackTest struct {
	receipt          PublishedReceiptTestConfig
	endpoint         netip.AddrPort
	commandID, fence int64
}

func (g *RunnerGateway) followPublishedLoopback(
	ctx context.Context, local *Executor, registration *runnerpb.RegisterRequest,
	targets map[string][]netip.AddrPort, preparer *PlanPreparer, fixture publishedLoopbackTest,
) error {
	if !fixture.receipt.matchesRegistration(registration) || fixture.receipt.Python != preparer.python ||
		fixture.endpoint.Addr() != netip.AddrFrom4([4]byte{127, 0, 0, 1}) || fixture.endpoint.Port() == 0 ||
		fixture.commandID <= 0 || fixture.fence <= 0 {
		return ErrInvalid
	}
	const mockHost = "published-mock.example.test"
	host := mockHost
	if fixture.endpoint.Port() != 80 {
		host = net.JoinHostPort(host, strconv.Itoa(int(fixture.endpoint.Port())))
	}
	origin := "http://" + host
	endpoints := targets[origin]
	if len(targets) != 1 || len(endpoints) != 1 || endpoints[0] != fixture.endpoint {
		return ErrInvalid
	}
	return g.followCommands(ctx, local, registration, nil,
		func(ctx context.Context, command *runnerpb.RunnerCommand) error {
			input := command.GetDatasetInput()
			if command.GetCommandId() != fixture.commandID || command.GetLease().GetFencingToken() != fixture.fence ||
				input.GetEndRow()-input.GetStartRow() != 1 || command.GetFormalPlan().GetTargetOrigin() != origin {
				return ErrInvalid
			}
			return runFormalCommand(ctx, local, command, []netip.AddrPort{fixture.endpoint}, g.authorizeConnection,
				func(ctx context.Context, command *runnerpb.RunnerCommand, target *TargetClient) error {
					target.lookup = func(_ context.Context, _, host string) ([]netip.Addr, error) {
						if host != mockHost {
							return nil, errTargetDenied
						}
						return []netip.Addr{fixture.endpoint.Addr()}, nil
					}
					return local.runPreparedPlan(ctx, command, target, preparer)
				})
		}, &fixture.receipt, false, false)
}

// FollowPublishedPreparedPlans explicitly advertises and executes fixed published
// HTTP jobs. The Gateway must independently enable this certificate-bound node.
// Reuse the supervised executor/root on reconnect; a claimed fence never restarts.
func (g *RunnerGateway) FollowPublishedPreparedPlans(
	ctx context.Context, local *Executor, registration *runnerpb.RegisterRequest,
	targets map[string][]netip.AddrPort, preparer *PlanPreparer,
) error {
	return g.followPublishedPreparedPlans(ctx, local, registration, targets, preparer, false)
}

// FollowPublishedPreparedPlansWithSecrets opts into fresh, certificate-bound secret resolution.
func (g *RunnerGateway) FollowPublishedPreparedPlansWithSecrets(
	ctx context.Context, local *Executor, registration *runnerpb.RegisterRequest,
	targets map[string][]netip.AddrPort, preparer *PlanPreparer,
) error {
	return g.followPublishedPreparedPlans(ctx, local, registration, targets, preparer, true)
}

func (g *RunnerGateway) followPublishedPreparedPlans(
	ctx context.Context, local *Executor, registration *runnerpb.RegisterRequest,
	targets map[string][]netip.AddrPort, preparer *PlanPreparer, allowSecrets bool,
) error {
	if local == nil || local.supervisorPath == "" || preparer == nil || preparer.python == "" || len(targets) == 0 {
		return ErrInvalid
	}
	return g.followCommands(ctx, local, registration, nil,
		func(ctx context.Context, command *runnerpb.RunnerCommand) error {
			published, err := snapshotPublication(command.GetFormalPlan().GetSnapshotJson())
			if err != nil || !published || !datasetDigest.MatchString(command.GetFormalPlan().GetPlanSha256()) {
				return ErrInvalid
			}
			refs, err := planReferencesSecrets(command)
			if err != nil || (refs && !allowSecrets) {
				return ErrInvalid
			}
			return runFormalCommand(ctx, local, command, targets[command.GetFormalPlan().GetTargetOrigin()],
				g.authorizeConnection, func(ctx context.Context, command *runnerpb.RunnerCommand, target *TargetClient) error {
					if g.lookup != nil {
						target.lookup = g.lookup
					}
					if allowSecrets {
						target.resolveSecrets = func(ctx context.Context, refs []runtimeSecretReference) ([]runtimeSecretValue, error) {
							return g.resolveRuntimeSecrets(ctx, command, refs)
						}
					}
					return local.runPreparedPlan(ctx, command, target, preparer)
				})
		}, nil, true, allowSecrets)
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

	state, exhaustion, samples := e.supervisePreparedPlan(work, command, target, preparer)
	if err := sealPlanMetrics(command, preparer, samples, state == Completed); err != nil {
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
	// An execution failure is terminal local evidence, and the receipt
	// still acknowledges delivery of this command.
	return nil
}

func executePreparedPlan(
	ctx context.Context, command *runnerpb.RunnerCommand, target *TargetClient, preparer *PlanPreparer,
	observe func(httpSample) error,
) (State, string) {
	batch, err := preparer.Prepare(ctx, command)
	if err != nil {
		return Failed, ""
	}
	for _, row := range batch.Rows {
		if ctx.Err() != nil {
			return Stopped, ""
		}
		sample := observeRequest(ctx, row, target)
		if observe != nil && observe(sample) != nil {
			return Failed, ""
		}
		if sample.Status != "success" {
			return Failed, ""
		}
	}
	return Completed, batch.Exhaustion
}
