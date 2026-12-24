package nativeexecutor

import (
	"context"
	"crypto/tls"
	"crypto/x509"
	"errors"
	"fmt"
	"io"
	"net/netip"
	"regexp"
	"time"

	"github.com/chkch/PTS/runner/runnerpb"
	"google.golang.org/grpc"
	"google.golang.org/grpc/credentials"
	"google.golang.org/protobuf/types/known/emptypb"
)

// RunnerGateway is the internal, mutually authenticated Runner control-plane client.
type RunnerGateway struct {
	lookup     func(context.Context, string, string) ([]netip.Addr, error)
	connection *grpc.ClientConn
	client     runnerpb.RunnerGatewayClient
	// Set only by the same-host integration test before opening a session.
	publishedLoopback *publishedLoopbackTest
}

func NewRunnerGateway(
	target, serverName string, roots *x509.CertPool, identity tls.Certificate,
) (*RunnerGateway, error) {
	if target == "" || serverName == "" || roots == nil ||
		len(identity.Certificate) == 0 || identity.PrivateKey == nil {
		return nil, errors.New("gateway target, server name, CA, and client key pair are required")
	}
	connection, err := grpc.NewClient(target, grpc.WithTransportCredentials(credentials.NewTLS(
		&tls.Config{
			MinVersion: tls.VersionTLS12, ServerName: serverName,
			RootCAs: roots, Certificates: []tls.Certificate{identity},
		},
	)))
	if err != nil {
		return nil, err
	}
	return &RunnerGateway{
		connection: connection,
		client:     runnerpb.NewRunnerGatewayClient(connection),
	}, nil
}

func (g *RunnerGateway) Close() error {
	return g.connection.Close()
}

// Reconcile registers the Runner and confirms only leases with local stop evidence.
// The caller supplies a bounded context and can retry with a fresh context after a failure.
func (g *RunnerGateway) Reconcile(
	ctx context.Context, local *Executor, registration *runnerpb.RegisterRequest,
) error {
	if local == nil || registration.GetNodeId() == "" {
		return ErrInvalid
	}
	registered, err := g.client.Register(ctx, registration)
	if err != nil {
		return fmt.Errorf("register Runner: %w", err)
	}
	if registered.GetRunnerId() != registration.GetNodeId() {
		return errors.New("gateway returned a mismatched Runner ID")
	}

	return g.reconcileOpenLeases(ctx, local)
}

func (g *RunnerGateway) reconcileOpenLeases(ctx context.Context, local *Executor) error {
	var cursor int64
	for {
		page, err := g.client.ListOpenLeases(ctx, &runnerpb.ListOpenLeasesRequest{
			AfterFencingToken: cursor,
		})
		if err != nil {
			return fmt.Errorf("list open leases: %w", err)
		}

		last := cursor
		for _, lease := range page.GetLeases() {
			token := lease.GetFencingToken()
			if lease.GetKey() == nil || token <= last {
				return errors.New("gateway returned an invalid open lease")
			}
			last = token
			if lease.GetStopRequested() {
				r, err := local.lookup(leaseRunID(uint64(token)))
				if err == nil && r.cancelPlan != nil {
					if err := local.Stop(ctx, leaseRunID(uint64(token)), uint64(token)); err != nil {
						return err
					}
				}
			}
			if err := g.confirmKnownStop(ctx, local, lease); err != nil {
				return err
			}
		}

		next := page.GetNextAfterFencingToken()
		if next == 0 {
			return nil
		}
		if next != last || next <= cursor {
			return errors.New("gateway returned an invalid lease cursor")
		}
		cursor = next
	}
}

func (g *RunnerGateway) confirmKnownStop(
	ctx context.Context, local *Executor, lease *runnerpb.OpenLease,
) error {
	token := lease.GetFencingToken()
	confirmation, err := local.ConfirmLeaseStopped(ctx, uint64(token))
	if errors.Is(err, ErrNotFound) || errors.Is(err, ErrLeaseUnconfirmed) {
		return nil
	}
	if err != nil {
		return fmt.Errorf("check local stop for lease %d: %w", token, err)
	}
	var exhaustion runnerpb.DatasetExhaustion
	switch confirmation.DatasetExhaustion {
	case "stop_run":
		exhaustion = runnerpb.DatasetExhaustion_DATASET_EXHAUSTION_STOP_RUN
	case "stop_chain":
		exhaustion = runnerpb.DatasetExhaustion_DATASET_EXHAUSTION_STOP_CHAIN
	}
	_, err = g.client.ConfirmStopped(ctx, &runnerpb.ConfirmStoppedRequest{
		Key:               lease.GetKey(),
		FencingToken:      int64(confirmation.FencingToken),
		DatasetExhaustion: exhaustion,
	})
	if err != nil {
		return fmt.Errorf("confirm stop for lease %d: %w", token, err)
	}
	return nil
}

// FollowCommands reconciles on connection and consumes one control-stream session.
// A new call after a connection failure also replays any unacknowledged notices.
func (g *RunnerGateway) FollowCommands(
	ctx context.Context, local *Executor, registration *runnerpb.RegisterRequest,
) error {
	return g.followCommands(ctx, local, registration, nil, nil, nil, false, false)
}

// FollowDatasetCommands also receives P04 reservations. The handler must honor
// its lease-bounded context and handle replay of the same command ID and fence.
// Returning nil acknowledges receipt. A handler error ends the current stream.
func (g *RunnerGateway) FollowDatasetCommands(
	ctx context.Context, local *Executor, registration *runnerpb.RegisterRequest,
	handle func(context.Context, *runnerpb.RunnerCommand) error,
) error {
	if handle == nil {
		return ErrInvalid
	}
	return g.followCommands(ctx, local, registration, handle, nil, nil, false, false)
}

func (g *RunnerGateway) followCommands(
	ctx context.Context, local *Executor, registration *runnerpb.RegisterRequest,
	handle func(context.Context, *runnerpb.RunnerCommand) error,
	handlePlan func(context.Context, *runnerpb.RunnerCommand) error,
	receiptTest *PublishedReceiptTestConfig,
	publishedJobs bool,
	runtimeSecrets bool,
	serialHandlers ...func(context.Context, *runnerpb.RunnerCommand) error,
) error {
	if len(serialHandlers) > 1 || (len(serialHandlers) == 1 && serialHandlers[0] == nil) {
		return ErrInvalid
	}
	serialEnabled := len(serialHandlers) == 1
	if serialEnabled && !publishedJobs {
		return ErrInvalid
	}
	if err := g.Reconcile(ctx, local, registration); err != nil {
		return err
	}
	session, cancel := context.WithCancelCause(ctx)
	defer cancel(nil)
	stream, err := g.client.Connect(session)
	if err != nil {
		return fmt.Errorf("open Runner control stream: %w", err)
	}
	ready := &runnerpb.RunnerEvent{Event: &runnerpb.RunnerEvent_Ready{Ready: &emptypb.Empty{}}}
	ready.Capabilities = []runnerpb.RunnerCapability{runnerpb.RunnerCapability_RUNNER_CAPABILITY_STOP_REQUEST_V1}
	if handle != nil || serialEnabled {
		ready.Capabilities = append(ready.Capabilities, runnerpb.RunnerCapability_RUNNER_CAPABILITY_DATASET_INPUT_V1)
	}
	if handlePlan != nil || receiptTest != nil || serialEnabled {
		ready.Capabilities = append(ready.Capabilities, runnerpb.RunnerCapability_RUNNER_CAPABILITY_FORMAL_PLAN_V1)
	}
	if receiptTest != nil || publishedJobs {
		ready.Capabilities = append(ready.Capabilities, runnerpb.RunnerCapability_RUNNER_CAPABILITY_PUBLISHED_SNAPSHOT_V1)
	}
	if runtimeSecrets && publishedJobs && (handlePlan != nil || serialEnabled) {
		ready.Capabilities = append(ready.Capabilities, runnerpb.RunnerCapability_RUNNER_CAPABILITY_RUNTIME_SECRETS_V1)
	}
	if serialEnabled {
		ready.Capabilities = append(ready.Capabilities, runnerpb.RunnerCapability_RUNNER_CAPABILITY_SERIAL_PLAN_V1)
	}
	if err := stream.Send(ready); err != nil {
		return fmt.Errorf("open Runner control session: %w", err)
	}

	if handle != nil || handlePlan != nil || serialEnabled {
		done := make(chan struct{})
		go func() {
			defer close(done)
			if err := g.followCompletions(session, local); err != nil && session.Err() == nil {
				cancel(err)
			}
		}()
		defer func() {
			cancel(nil)
			<-done
		}()
	}

	receive := stream.Recv
	if handlePlan != nil || serialEnabled {
		// Keep reading while formal work is running so a lost stream
		// cancels the active command even while its receipt is pending.
		commands := make(chan *runnerpb.RunnerCommand)
		go func() {
			for {
				command, err := stream.Recv()
				if err != nil {
					cancel(err)
					return
				}
				select {
				case commands <- command:
				case <-session.Done():
					return
				}
			}
		}()
		receive = func() (*runnerpb.RunnerCommand, error) {
			select {
			case command := <-commands:
				return command, nil
			case <-session.Done():
				return nil, context.Cause(session)
			}
		}
	}
	for {
		command, err := receive()
		if cause := context.Cause(session); cause != nil && !errors.Is(cause, io.EOF) {
			return cause
		}
		if errors.Is(err, io.EOF) {
			return nil
		}
		if err != nil {
			return fmt.Errorf("receive Runner command: %w", err)
		}
		id := command.GetCommandId()
		commandLease := command.GetLease()
		if id <= 0 || commandLease.GetKey() == nil || commandLease.GetFencingToken() <= 0 {
			return errors.New("invalid Runner command")
		}
		if command.GetSerialPlan() != nil {
			if !serialEnabled || command.GetFormalPlan() != nil {
				return errors.New("serial command requires an advertised handler")
			}
			err = handleDatasetCommand(session, command, serialHandlers[0])
		} else if command.GetFormalPlan() != nil {
			if receiptTest != nil {
				err = handleDatasetCommand(session, command, func(ctx context.Context, command *runnerpb.RunnerCommand) error {
					if err := receiptTest.validate(ctx, command); err != nil || handlePlan == nil {
						return err
					}
					return handlePlan(ctx, command)
				})
			} else if handlePlan != nil {
				err = handleDatasetCommand(session, command, handlePlan)
			} else {
				return errors.New("formal command requires an advertised handler")
			}
		} else if command.GetDatasetInput() != nil {
			err = handleDatasetCommand(session, command, handle)
		} else {
			err = g.applyCommand(session, local, command)
		}
		if cause := context.Cause(session); cause != nil {
			if errors.Is(cause, io.EOF) {
				return nil
			}
			return cause
		}
		if err != nil {
			return fmt.Errorf("apply Runner command %d: %w", id, err)
		}
		if err := stream.Send(&runnerpb.RunnerEvent{
			Event: &runnerpb.RunnerEvent_AckCommandId{AckCommandId: id},
		}); err != nil {
			return fmt.Errorf("acknowledge Runner command %d: %w", id, err)
		}
	}
}

// Reconcile terminal work even when the Gateway has no commands to send.
func (g *RunnerGateway) followCompletions(ctx context.Context, local *Executor) error {
	ticker := time.NewTicker(time.Second)
	defer ticker.Stop()
	for {
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-ticker.C:
			bounded, cancel := context.WithTimeout(ctx, 5*time.Second)
			err := g.reconcileOpenLeases(bounded, local)
			cancel()
			if err != nil {
				return err
			}
		}
	}
}

func (g *RunnerGateway) applyCommand(
	ctx context.Context, local *Executor, command *runnerpb.RunnerCommand,
) error {
	lease := command.GetLease()
	switch command.GetNoticeType() {
	case runnerpb.LeaseNoticeType_LEASE_NOTICE_TYPE_RESERVED:
		return g.confirmKnownStop(ctx, local, lease)
	case runnerpb.LeaseNoticeType_LEASE_NOTICE_TYPE_CLOSED,
		runnerpb.LeaseNoticeType_LEASE_NOTICE_TYPE_STOP_REQUESTED:
		_, err := local.StopLease(ctx, uint64(lease.GetFencingToken()))
		if errors.Is(err, ErrNotFound) {
			return nil
		}
		if err == nil && command.GetNoticeType() == runnerpb.LeaseNoticeType_LEASE_NOTICE_TYPE_STOP_REQUESTED {
			return g.confirmKnownStop(ctx, local, lease)
		}
		return err
	default:
		return errors.New("unknown Runner command type")
	}
}

var (
	datasetDigest = regexp.MustCompile(`^[0-9a-f]{64}$`)
	datasetSeed   = regexp.MustCompile(`^(0|-?[1-9][0-9]*)$`)
)

func handleDatasetCommand(
	ctx context.Context, command *runnerpb.RunnerCommand,
	handle func(context.Context, *runnerpb.RunnerCommand) error,
) error {
	if handle == nil {
		return errors.New("dataset command requires an advertised handler")
	}
	lease := command.GetLease()
	key := lease.GetKey()
	deadline := lease.GetExpiresAt()
	input := command.GetDatasetInput()
	ref := input.GetRef()
	if command.GetCommandId() <= 0 || lease.GetFencingToken() <= 0 ||
		command.GetNoticeType() != runnerpb.LeaseNoticeType_LEASE_NOTICE_TYPE_RESERVED ||
		key.GetProjectId() == "" || key.GetRunId() == "" || key.GetShardId() == "" ||
		key.GetAttempt() <= 0 || lease.GetRevision() < 0 || deadline.CheckValid() != nil ||
		ref.GetProjectId() != key.GetProjectId() || ref.GetDatasetId() == "" || ref.GetVersion() <= 0 ||
		!datasetDigest.MatchString(ref.GetContentSha256()) || !datasetDigest.MatchString(ref.GetSchemaSha256()) ||
		input.GetStartRow() < 0 || input.GetEndRow() <= input.GetStartRow() {
		return errors.New("invalid dataset reservation")
	}
	policy := input.GetReadPolicy()
	if policy.GetMode() != "unique" ||
		(policy.GetExhaustion() != "stop_run" && policy.GetExhaustion() != "stop_chain") ||
		(policy.GetOrder() != "sequential" && policy.GetOrder() != "random") ||
		(policy.Seed != nil && (policy.GetOrder() != "random" || !datasetSeed.MatchString(policy.GetSeed()))) {
		return errors.New("invalid dataset read policy")
	}
	bounded, cancel := context.WithDeadline(ctx, deadline.AsTime())
	defer cancel()
	if err := bounded.Err(); err != nil {
		return err
	}
	if err := handle(bounded, command); err != nil {
		return err
	}
	return bounded.Err()
}
