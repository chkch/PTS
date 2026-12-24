package nativeexecutor

import (
	"context"
	"slices"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/chkch/PTS/runner/runnerpb"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
)

type serialRoutingServer struct {
	receiptStreamServer
	started <-chan struct{}
}

func (s *serialRoutingServer) Connect(stream grpc.BidiStreamingServer[runnerpb.RunnerEvent, runnerpb.RunnerCommand]) error {
	if s.started == nil {
		return s.receiptStreamServer.Connect(stream)
	}
	ready, err := stream.Recv()
	if err != nil {
		return err
	}
	if ready.GetReady() == nil || !slices.Equal(ready.GetCapabilities(), s.want) {
		return status.Error(codes.InvalidArgument, "wrong serial capabilities")
	}
	if err := stream.Send(s.command); err != nil {
		return err
	}
	select {
	case <-s.started:
		s.result <- 0
		return nil
	case <-stream.Context().Done():
		return stream.Context().Err()
	}
}

func TestSerialControlRoutingRequiresExplicitHandlerAndCancelsOnStreamLoss(t *testing.T) {
	for _, mode := range []string{"acknowledged", "with-secrets", "mixed", "invalid-range", "disconnected"} {
		t.Run(mode, func(t *testing.T) {
			ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
			defer cancel()
			local, err := New(t.TempDir())
			if err != nil {
				t.Fatal(err)
			}
			defer local.Close(ctx)
			command := publishedReceiptCommand()
			command.FormalPlan = nil
			command.SerialPlan = &runnerpb.SerialFormalPlan{PlanSha256: strings.Repeat("a", 64), PlanJson: []byte(`{}`)}
			if mode == "mixed" {
				command.FormalPlan = &runnerpb.FormalPlan{}
			}
			if mode == "invalid-range" {
				command.DatasetInput.EndRow = 0
			}
			want := []runnerpb.RunnerCapability{runnerpb.RunnerCapability_RUNNER_CAPABILITY_STOP_REQUEST_V1, runnerpb.RunnerCapability_RUNNER_CAPABILITY_DATASET_INPUT_V1, runnerpb.RunnerCapability_RUNNER_CAPABILITY_FORMAL_PLAN_V1, runnerpb.RunnerCapability_RUNNER_CAPABILITY_PUBLISHED_SNAPSHOT_V1}
			if mode == "with-secrets" {
				want = append(want, runnerpb.RunnerCapability_RUNNER_CAPABILITY_RUNTIME_SECRETS_V1)
			}
			want = append(want, runnerpb.RunnerCapability_RUNNER_CAPABILITY_SERIAL_PLAN_V1)
			started := make(chan struct{})
			service := &serialRoutingServer{receiptStreamServer: receiptStreamServer{t: t, command: command, want: want, result: make(chan int64, 1)}}
			if mode == "disconnected" {
				service.started = started
			}
			gateway := receiptTLSGateway(t, service, receiptRegistration.NodeId)
			var called, cancelled atomic.Bool
			handler := func(work context.Context, got *runnerpb.RunnerCommand) error {
				called.Store(true)
				if got.GetCommandId() != command.GetCommandId() || got.GetSerialPlan() == nil {
					t.Error("serial command identity lost")
				}
				if _, ok := work.Deadline(); !ok {
					t.Error("serial handler lacks lease deadline")
				}
				if mode == "disconnected" {
					close(started)
					<-work.Done()
					cancelled.Store(true)
					return work.Err()
				}
				return nil
			}
			err = gateway.followCommands(ctx, local, receiptRegistration, nil, nil, nil, true, mode == "with-secrets", handler)
			rejected := mode == "mixed" || mode == "invalid-range"
			if (err != nil) != rejected || called.Load() == rejected {
				t.Fatalf("wrong serial dispatch called=%v error=%v", called.Load(), err)
			}
			if mode == "disconnected" && !cancelled.Load() {
				t.Fatal("lost control stream left active work")
			}
			select {
			case ack := <-service.result:
				expected := command.GetCommandId()
				if rejected || mode == "disconnected" {
					expected = 0
				}
				if ack != expected {
					t.Fatalf("ACK=%d want=%d", ack, expected)
				}
			case <-ctx.Done():
				t.Fatal(ctx.Err())
			}
		})
	}
}

func TestSerialControlRejectsIncompleteOptInBeforeConnecting(t *testing.T) {
	var gateway *RunnerGateway
	handler := func(context.Context, *runnerpb.RunnerCommand) error { return nil }
	if err := gateway.followCommands(context.Background(), nil, nil, nil, nil, nil, false, false, handler); err == nil {
		t.Fatal("serial without published prerequisites accepted")
	}
	if err := gateway.followCommands(context.Background(), nil, nil, nil, nil, nil, true, false, nil); err == nil {
		t.Fatal("nil serial handler accepted")
	}
	if err := gateway.followCommands(context.Background(), nil, nil, nil, nil, nil, true, false, handler, handler); err == nil {
		t.Fatal("multiple serial handlers accepted")
	}
}
