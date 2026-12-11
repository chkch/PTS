package nativeexecutor

import (
	"context"
	"crypto/tls"
	"crypto/x509"
	"errors"
	"fmt"

	"github.com/chkch/PTS/poc/native-executor/runnerpb"
	"google.golang.org/grpc"
	"google.golang.org/grpc/credentials"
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
			confirmation, err := local.ConfirmLeaseStopped(ctx, uint64(token))
			if errors.Is(err, ErrNotFound) || errors.Is(err, ErrLeaseUnconfirmed) {
				continue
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
