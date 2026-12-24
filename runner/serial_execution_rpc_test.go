package nativeexecutor

import (
	"context"
	"errors"
	"strings"
	"testing"
	"time"

	"github.com/chkch/PTS/runner/runnerpb"
	"google.golang.org/protobuf/proto"
	"google.golang.org/protobuf/types/known/emptypb"
)

type serialExecutionRPCServer struct {
	runnerpb.UnimplementedRunnerGatewayServer
	test        *testing.T
	badProgress bool
}

func (s *serialExecutionRPCServer) check(ctx context.Context, command, fence int64, step *runnerpb.SerialStepIdentity) {
	s.test.Helper()
	deadline, ok := ctx.Deadline()
	if !ok || time.Until(deadline) > 5*time.Second || command != 31 || fence != 42 ||
		step.GetPlanSha256() != strings.Repeat("a", 64) || step.GetStepSha256() != strings.Repeat("b", 64) ||
		step.RowIndex == nil || step.GetRowIndex() != 3 || step.Revision == nil || step.GetRevision() != 7 || step.GetStepNumber() != 2 {
		s.test.Error("exact full serial identity or bounded deadline changed")
	}
}
func (s *serialExecutionRPCServer) AuthorizeSerialConnection(ctx context.Context, r *runnerpb.AuthorizeSerialConnectionRequest) (*emptypb.Empty, error) {
	s.check(ctx, r.GetCommandId(), r.GetFencingToken(), r.GetStep())
	return &emptypb.Empty{}, nil
}
func (s *serialExecutionRPCServer) ConfirmSerialStep(ctx context.Context, r *runnerpb.ConfirmSerialStepRequest) (*runnerpb.SerialProgress, error) {
	s.check(ctx, r.GetCommandId(), r.GetFencingToken(), r.GetStep())
	if r.Succeeded == nil || r.GetSucceeded() {
		s.test.Error("explicit false outcome was not transmitted")
	}
	progress := &runnerpb.SerialProgress{RowIndex: 4, StepNumber: 1, Revision: 8, FailedTransactions: 1}
	if s.badProgress {
		progress.Revision = 99
	}
	return progress, nil
}
func serialRPCIdentity() *runnerpb.SerialStepIdentity {
	return &runnerpb.SerialStepIdentity{PlanSha256: strings.Repeat("a", 64), StepNumber: 2,
		StepSha256: strings.Repeat("b", 64), RowIndex: proto.Int64(3), Revision: proto.Int64(7)}
}
func TestSerialExecutionRPCTransportsExactPositionAndExplicitFalse(t *testing.T) {
	gateway := testRunnerGateway(t, &serialExecutionRPCServer{test: t})
	identity := serialRPCIdentity()
	if err := gateway.AuthorizeSerialExecutionStep(context.Background(), 31, 42, identity); err != nil {
		t.Fatal(err)
	}
	first, err := gateway.ConfirmSerialExecutionStep(context.Background(), 31, 42, identity, false)
	if err != nil {
		t.Fatal(err)
	}
	repeated, err := gateway.ConfirmSerialExecutionStep(context.Background(), 31, 42, identity, false)
	if err != nil || !proto.Equal(first, repeated) {
		t.Fatal("identical receipt changed", err)
	}
}
func TestSerialExecutionRPCRejectsInvalidReturnedRevision(t *testing.T) {
	gateway := testRunnerGateway(t, &serialExecutionRPCServer{test: t, badProgress: true})
	if _, err := gateway.ConfirmSerialExecutionStep(context.Background(), 31, 42, serialRPCIdentity(), false); !errors.Is(err, ErrInvalid) {
		t.Fatal("bad transition accepted", err)
	}
}
func TestSerialExecutionRPCRejectsMissingOrNegativePositionsBeforeSend(t *testing.T) {
	gateway := testRunnerGateway(t, &serialExecutionRPCServer{test: t})
	for _, mode := range []string{"row-missing", "revision-missing", "negative-row", "negative-revision", "plan", "position"} {
		t.Run(mode, func(t *testing.T) {
			identity := serialRPCIdentity()
			switch mode {
			case "row-missing":
				identity.RowIndex = nil
			case "revision-missing":
				identity.Revision = nil
			case "negative-row":
				identity.RowIndex = proto.Int64(-1)
			case "negative-revision":
				identity.Revision = proto.Int64(-1)
			case "plan":
				identity.PlanSha256 = ""
			case "position":
				identity.StepNumber = 0
			}
			if err := gateway.AuthorizeSerialExecutionStep(context.Background(), 31, 42, identity); !errors.Is(err, ErrInvalid) {
				t.Fatal(err)
			}
			if _, err := gateway.ConfirmSerialExecutionStep(context.Background(), 31, 42, identity, false); !errors.Is(err, ErrInvalid) {
				t.Fatal(err)
			}
		})
	}
}
