package nativeexecutor

import (
	"context"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"net/netip"
	"os"
	"strings"
	"testing"
	"time"

	"github.com/chkch/PTS/poc/native-executor/runnerpb"
	"google.golang.org/grpc/codes"
	grpcstatus "google.golang.org/grpc/status"
)

func TestFormalPlanDeploymentRunner(t *testing.T) {
	configPath := os.Getenv("PTS_TEST_FORMAL_PLAN_RUNNER")
	if configPath == "" {
		t.Skip("formal plan deployment subprocess")
	}
	var config struct {
		Gateway, ServerCA, Certificate, Key, Root, Origin, Endpoint, Result string
	}
	content, err := os.ReadFile(configPath)
	if err != nil {
		t.Fatal(err)
	}
	if err := json.Unmarshal(content, &config); err != nil {
		t.Fatal(err)
	}
	pem, err := os.ReadFile(config.ServerCA)
	if err != nil {
		t.Fatal(err)
	}
	roots := x509.NewCertPool()
	if !roots.AppendCertsFromPEM(pem) {
		t.Fatal("invalid server CA")
	}
	pair, err := tls.LoadX509KeyPair(config.Certificate, config.Key)
	if err != nil {
		t.Fatal(err)
	}
	gateway, err := NewRunnerGateway(config.Gateway, "localhost", roots, pair)
	if err != nil {
		t.Fatal(err)
	}
	defer gateway.Close()
	local, err := New(config.Root)
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	go func() {
		var signal [1]byte
		os.Stdin.Read(signal[:])
		cancel()
	}()
	registration := &runnerpb.RegisterRequest{NodeId: "n", NodeName: "n", AgentVersion: "test"}
	targets := map[string][]netip.AddrPort{config.Origin: {netip.MustParseAddrPort(config.Endpoint)}}
	called := false
	err = gateway.FollowPlanCommands(ctx, local, registration, targets,
		func(bounded context.Context, command *runnerpb.RunnerCommand, target *TargetClient) error {
			called = true
			if command.GetFormalPlan().GetTargetOrigin() != config.Origin ||
				!strings.Contains(string(command.GetFormalPlan().GetSnapshotJson()), "/orders") ||
				command.GetDatasetInput().GetEndRow()-command.GetDatasetInput().GetStartRow() != 2 {
				return errors.New("incorrect plan or allocated dataset")
			}
			// Supply a controlled DNS answer without altering the host resolver.
			target.lookup = func(context.Context, string, string) ([]netip.Addr, error) {
				return []netip.Addr{netip.MustParseAddr("127.0.0.1")}, nil
			}
			request, err := http.NewRequestWithContext(bounded, http.MethodGet, config.Origin+"/orders", nil)
			if err != nil {
				return err
			}
			response, err := target.Do(request)
			switch config.Result {
			case "allowed", "revoked_between":
				if err != nil {
					return err
				}
				response.Body.Close()
				if response.StatusCode != http.StatusNoContent {
					return fmt.Errorf("unexpected HTTP status %d", response.StatusCode)
				}
				if config.Result == "revoked_between" {
					response, err = target.Do(request.Clone(bounded))
					if response != nil {
						response.Body.Close()
					}
					if grpcstatus.Code(err) != codes.PermissionDenied {
						return fmt.Errorf("second connection did not recheck approval: %w", err)
					}
				}
			case "revoked":
				if grpcstatus.Code(err) != codes.PermissionDenied {
					return fmt.Errorf("expected a revoked approval, got %w", err)
				}
			case "endpoint":
				if !errors.Is(err, errTargetDenied) {
					return fmt.Errorf("expected a rejected endpoint, got %w", err)
				}
			case "redirect":
				if !errors.Is(err, errRedirect) {
					return fmt.Errorf("expected a rejected redirect, got %w", err)
				}
			default:
				return errors.New("unknown deployment result")
			}
			return nil
		})
	if !errors.Is(err, context.Canceled) || !called {
		t.Fatalf("formal session did not complete: %v", err)
	}
}
