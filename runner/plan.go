package nativeexecutor

import (
	"context"
	"errors"
	"net/netip"
	"os"
	"path/filepath"
	"strconv"
	"time"

	"github.com/chkch/PTS/runner/runnerpb"
)

// FollowPlanCommands consumes formal plans using a trusted, locally configured
// origin-to-endpoint map. The map belongs to the caller and must stay immutable
// while the session runs. The handler must use the supplied HTTP client for
// target requests and finish within the supplied context.
func (g *RunnerGateway) FollowPlanCommands(
	ctx context.Context, local *Executor, registration *runnerpb.RegisterRequest,
	targets map[string][]netip.AddrPort,
	handle func(context.Context, *runnerpb.RunnerCommand, *TargetClient) error,
) error {
	if len(targets) == 0 || handle == nil {
		return ErrInvalid
	}
	return g.followCommands(ctx, local, registration, nil,
		func(ctx context.Context, command *runnerpb.RunnerCommand) error {
			return handleFormalCommand(ctx, local, command, targets, g.authorizeConnection, handle)
		}, nil, false, false)
}

func (g *RunnerGateway) authorizeConnection(ctx context.Context, request *runnerpb.AuthorizeConnectionRequest) error {
	bounded, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()
	_, err := g.client.AuthorizeConnection(bounded, request)
	return err
}

func handleFormalCommand(
	ctx context.Context, local *Executor, command *runnerpb.RunnerCommand,
	targets map[string][]netip.AddrPort,
	authorize func(context.Context, *runnerpb.AuthorizeConnectionRequest) error,
	handle func(context.Context, *runnerpb.RunnerCommand, *TargetClient) error,
) error {
	plan := command.GetFormalPlan()
	published, err := snapshotPublication(plan.GetSnapshotJson())
	if err != nil || published || !datasetDigest.MatchString(plan.GetPlanSha256()) {
		return ErrInvalid
	}
	return runFormalCommand(ctx, local, command, targets[plan.GetTargetOrigin()], authorize, handle)
}

func runFormalCommand(
	ctx context.Context, local *Executor, command *runnerpb.RunnerCommand, endpoints []netip.AddrPort,
	authorize func(context.Context, *runnerpb.AuthorizeConnectionRequest) error,
	handle func(context.Context, *runnerpb.RunnerCommand, *TargetClient) error,
) error {
	plan := command.GetFormalPlan()
	request := &runnerpb.AuthorizeConnectionRequest{
		CommandId: command.GetCommandId(), FencingToken: command.GetLease().GetFencingToken(),
		PlanSha256: plan.GetPlanSha256(),
	}
	target, err := NewTargetClient(plan.GetTargetOrigin(), endpoints, func(ctx context.Context) error {
		return authorize(ctx, request)
	})
	if err != nil {
		return err
	}
	scope, cancel := context.WithCancel(ctx)
	defer cancel()
	target.scope = scope
	if err := scope.Err(); err != nil {
		return err
	}
	// Keep the claim on disk even if work is interrupted before its receipt
	// reaches the gateway. A later process must not restart the same fence.
	claim := filepath.Join(local.Root(), ".formal-"+strconv.FormatInt(request.FencingToken, 10))
	if err := os.Mkdir(claim, 0700); err != nil {
		if errors.Is(err, os.ErrExist) {
			return nil
		}
		return err
	}
	return handle(scope, command, target)
}
