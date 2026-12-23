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
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/chkch/PTS/runner/runnerpb"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	grpcstatus "google.golang.org/grpc/status"
	"google.golang.org/protobuf/proto"
)

func TestFormalPlanDeploymentRunner(t *testing.T) {
	configPath := os.Getenv("PTS_TEST_FORMAL_PLAN_RUNNER")
	if configPath == "" {
		t.Skip("formal plan deployment subprocess")
	}
	var config struct {
		Gateway, ServerCA, Certificate, Key, Root, Origin, Endpoint, Result string
		Python                                                              string
		PublishedCommand, PublishedFence                                    int64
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
	if strings.HasPrefix(config.Result, "published_") {
		address, err := netip.ParseAddrPort(config.Gateway)
		if err != nil || address.Addr() != netip.AddrFrom4([4]byte{127, 0, 0, 1}) {
			t.Fatal("published workload test requires an IPv4 loopback Gateway")
		}
	}
	gateway, err := NewRunnerGateway(config.Gateway, "localhost", roots, pair)
	if err != nil {
		t.Fatal(err)
	}
	defer gateway.Close()
	local, err := NewSupervised(config.Root, filepath.Join(filepath.Dir(os.Args[0]), "lease-supervisor"))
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
	loopback := func(context.Context, string, string) ([]netip.Addr, error) {
		return []netip.Addr{netip.MustParseAddr("127.0.0.1")}, nil
	}
	switch config.Result {
	case "published_job":
		preparer, err := NewPlanPreparer(config.Python)
		if err != nil {
			t.Fatal(err)
		}
		gateway.lookup = loopback
		err = gateway.FollowPublishedPreparedPlans(ctx, local, registration, targets, preparer)
		if !errors.Is(err, context.Canceled) {
			t.Fatalf("published HTTP job: %v", err)
		}
		return
	case "published_success", "published_revoked", "published_default", "published_invalid":
		preparer, err := NewPlanPreparer(config.Python)
		if err != nil {
			t.Fatal(err)
		}
		if config.Result == "published_default" {
			bounded, stop := context.WithTimeout(ctx, 2*time.Second)
			defer stop()
			ctx = bounded
		} else {
			gateway.publishedLoopback = &publishedLoopbackTest{
				receipt:   PublishedReceiptTestConfig{NodeID: "n", AgentVersion: "test", Python: config.Python},
				endpoint:  netip.MustParseAddrPort(config.Endpoint),
				commandID: config.PublishedCommand, fence: config.PublishedFence,
			}
		}
		err = gateway.FollowPreparedPlans(ctx, local, registration, targets, preparer)
		var want error = context.Canceled
		switch config.Result {
		case "published_default":
			want = context.DeadlineExceeded
		case "published_invalid":
			want = ErrInvalid
		}
		if !errors.Is(err, want) {
			t.Fatalf("published workload session: got %v, want %v", err, want)
		}
		return
	case "paused_deadline", "paused_disconnect", "lifecycle", "stop_pending", "workload_failure", "deadline", "disconnect", "restart":
		preparer, err := NewPlanPreparer(config.Python)
		if err != nil {
			t.Fatal(err)
		}
		gateway.lookup = loopback
		err = gateway.FollowPreparedPlans(ctx, local, registration, targets, preparer)
		expired := errors.Is(err, context.DeadlineExceeded)
		gatewayLost := grpcstatus.Code(err) == codes.Unavailable
		switch {
		case config.Result == "disconnect" && gatewayLost,
			config.Result == "paused_disconnect" && (gatewayLost || expired):
			if config.Result == "paused_disconnect" {
				// Keep Gateway offline until the original session has returned.
				if err := os.WriteFile(configPath+".session-ended", nil, 0o600); err != nil {
					t.Fatal(err)
				}
			}
			ready, cancel := context.WithTimeout(ctx, 5*time.Second)
			_, readyErr := gateway.client.Register(ready, registration, grpc.WaitForReady(true))
			cancel()
			if readyErr != nil {
				t.Fatal(readyErr)
			}
			// A fresh session reconciles before receiving any replay.
			err = gateway.FollowPreparedPlans(ctx, local, registration, targets, preparer)
		case (config.Result == "deadline" || config.Result == "paused_deadline") && expired:
			reconnect, cancel := context.WithTimeout(ctx, 5*time.Second)
			defer cancel()
			if err := gateway.Reconcile(reconnect, local, registration); err != nil {
				t.Fatal(err)
			}
			return
		}
		if !errors.Is(err, context.Canceled) {
			t.Fatalf("formal workload session: %v", err)
		}
		return
	}
	err = gateway.FollowPlanCommands(ctx, local, registration, targets,
		func(bounded context.Context, command *runnerpb.RunnerCommand, target *TargetClient) error {
			called = true
			if command.GetFormalPlan().GetTargetOrigin() != config.Origin ||
				!strings.Contains(string(command.GetFormalPlan().GetSnapshotJson()), "/orders") ||
				command.GetDatasetInput().GetEndRow()-command.GetDatasetInput().GetStartRow() != 2 {
				return errors.New("incorrect plan or allocated dataset")
			}
			// Supply a controlled DNS answer without altering the host resolver.
			target.lookup = loopback
			if config.Result == "rendered" {
				preparer, err := NewPlanPreparer(config.Python)
				if err != nil {
					return err
				}
				canceled, cancel := context.WithCancel(bounded)
				cancel()
				if _, err := preparer.Prepare(canceled, command); !errors.Is(err, context.Canceled) {
					return errors.New("canceled lease allowed preparation")
				}
				for _, change := range []func(*runnerpb.RunnerCommand){
					func(c *runnerpb.RunnerCommand) { c.FormalPlan.PlanSha256 = strings.Repeat("0", 64) },
					func(c *runnerpb.RunnerCommand) { c.FormalPlan.SnapshotJson = []byte(`{}`) },
					func(c *runnerpb.RunnerCommand) { c.FormalPlan.TargetOrigin = "http://elsewhere.example" },
					func(c *runnerpb.RunnerCommand) { c.DatasetInput.ReadPolicy.Exhaustion = "stop_run" },
				} {
					altered := proto.CloneOf(command)
					change(altered)
					if _, err := preparer.Prepare(bounded, altered); !errors.Is(err, errPreparePlan) {
						return errors.New("altered plan allowed preparation")
					}
				}
				batch, err := preparer.Prepare(bounded, command)
				if err != nil {
					return err
				}
				if batch.Exhaustion != "stop_chain" || len(batch.Rows) != 2 ||
					batch.Rows[0].Index != 2 || batch.Rows[1].Index != 3 {
					return errors.New("incorrect prepared row indices or exhaustion policy")
				}
				for _, row := range batch.Rows {
					response, err := row.Do(bounded, target)
					if err != nil {
						return err
					}
					response.Body.Close()
					if response.StatusCode != http.StatusNoContent {
						return errors.New("unexpected rendered HTTP status")
					}
				}
				return nil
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
