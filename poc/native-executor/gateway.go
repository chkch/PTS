package nativeexecutor

import (
	"context"
	"crypto/tls"
	"crypto/x509"
	"errors"
	"fmt"
	"io"

	"github.com/chkch/PTS/poc/native-executor/runnerpb"
	"google.golang.org/grpc"
	"google.golang.org/grpc/credentials"
	"google.golang.org/protobuf/types/known/emptypb"
)

// RunnerGateway is the internal, mutually authenticated Runner control-plane client.
type RunnerGateway struct {
	connection *grpc.ClientConn
	client     runnerpb.RunnerGatewayClient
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
	_, err = g.client.ConfirmStopped(ctx, &runnerpb.ConfirmStoppedRequest{
		Key:          lease.GetKey(),
		FencingToken: int64(confirmation.FencingToken),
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
	if err := g.Reconcile(ctx, local, registration); err != nil {
		return err
	}
	session, cancel := context.WithCancel(ctx)
	defer cancel()
	stream, err := g.client.Connect(session)
	if err != nil {
		return fmt.Errorf("open Runner control stream: %w", err)
	}
	if err := stream.Send(&runnerpb.RunnerEvent{
		Event: &runnerpb.RunnerEvent_Ready{Ready: &emptypb.Empty{}},
	}); err != nil {
		return fmt.Errorf("open Runner control session: %w", err)
	}

	for {
		command, err := stream.Recv()
		if errors.Is(err, io.EOF) {
			return nil
		}
		if err != nil {
			return fmt.Errorf("receive Runner command: %w", err)
		}
		if err := g.applyCommand(session, local, command); err != nil {
			return fmt.Errorf("apply Runner command %d: %w", command.GetCommandId(), err)
		}
		if err := stream.Send(&runnerpb.RunnerEvent{
			Event: &runnerpb.RunnerEvent_AckCommandId{AckCommandId: command.GetCommandId()},
		}); err != nil {
			return fmt.Errorf("acknowledge Runner command %d: %w", command.GetCommandId(), err)
		}
	}
}

func (g *RunnerGateway) applyCommand(
	ctx context.Context, local *Executor, command *runnerpb.RunnerCommand,
) error {
	lease := command.GetLease()
	if command.GetCommandId() <= 0 || lease.GetKey() == nil || lease.GetFencingToken() <= 0 {
		return errors.New("invalid Runner command")
	}
	switch command.GetNoticeType() {
	case runnerpb.LeaseNoticeType_LEASE_NOTICE_TYPE_RESERVED:
		return g.confirmKnownStop(ctx, local, lease)
	case runnerpb.LeaseNoticeType_LEASE_NOTICE_TYPE_CLOSED:
		_, err := local.StopLease(ctx, uint64(lease.GetFencingToken()))
		if errors.Is(err, ErrNotFound) {
			return nil
		}
		return err
	default:
		return errors.New("unknown Runner command type")
	}
}
