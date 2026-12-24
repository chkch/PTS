package nativeexecutor

import (
	"context"
	"strings"
	"testing"
	"time"

	"github.com/chkch/PTS/runner/runnerpb"
)

func TestExistingRunnerRejectsSerialCommandWithoutAdvertisingCapability(t *testing.T) {
	for _, mixed := range []bool{false, true} {
		t.Run(map[bool]string{false: "serial", true: "mixed"}[mixed], func(t *testing.T) {
			ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
			defer cancel()
			local, err := New(t.TempDir())
			if err != nil {
				t.Fatal(err)
			}
			defer local.Close(ctx)
			command := publishedReceiptCommand()
			command.SerialPlan = &runnerpb.SerialFormalPlan{PlanSha256: strings.Repeat("a", 64), PlanJson: []byte(`{}`)}
			if !mixed {
				command.FormalPlan = nil
			}
			service := &receiptStreamServer{t: t, command: command, result: make(chan int64, 1), want: []runnerpb.RunnerCapability{
				runnerpb.RunnerCapability_RUNNER_CAPABILITY_STOP_REQUEST_V1,
				runnerpb.RunnerCapability_RUNNER_CAPABILITY_DATASET_INPUT_V1,
			}}
			gateway := receiptTLSGateway(t, service, receiptRegistration.NodeId)
			called := false
			err = gateway.FollowDatasetCommands(ctx, local, receiptRegistration, func(context.Context, *runnerpb.RunnerCommand) error { called = true; return nil })
			if err == nil || !strings.Contains(err.Error(), "serial command requires an advertised handler") || called {
				t.Fatalf("unexpected dispatch: %v called=%v", err, called)
			}
			select {
			case ack := <-service.result:
				if ack != 0 {
					t.Fatalf("serial command acknowledged: %d", ack)
				}
			case <-ctx.Done():
				t.Fatal(ctx.Err())
			}
		})
	}
}
