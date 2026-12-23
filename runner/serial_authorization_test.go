package nativeexecutor

import (
	"context"
	"errors"
	"github.com/chkch/PTS/runner/runnerpb"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
	"google.golang.org/protobuf/types/known/emptypb"
	"strings"
	"sync"
	"testing"
	"time"
)

type serialAuthorizationServer struct {
	runnerpb.UnimplementedRunnerGatewayServer
	mu      sync.Mutex
	calls   int
	testing *testing.T
}

func (s *serialAuthorizationServer) AuthorizeSerialConnection(ctx context.Context,
	r *runnerpb.AuthorizeSerialConnectionRequest,
) (*emptypb.Empty, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.calls++
	deadline, ok := ctx.Deadline()
	if !ok || time.Until(deadline) > 5*time.Second || r.GetCommandId() != 31 || r.GetFencingToken() != 42 ||
		r.GetStep().GetPlanSha256() != strings.Repeat("a", 64) ||
		r.GetStep().GetStepSha256() != strings.Repeat("b", 64) || r.GetStep().GetStepNumber() != 2 {
		s.testing.Error("serial identity or bounded deadline changed on the wire")
	}
	if s.calls > 1 {
		return nil, status.Error(codes.PermissionDenied, "EXECUTION_NOT_APPROVED")
	}
	return &emptypb.Empty{}, nil
}

func TestSerialAuthorizationTransportsExactIdentityAndCurrentDenial(t *testing.T) {
	service := &serialAuthorizationServer{testing: t}
	gateway := testRunnerGateway(t, service)
	call := func() error {
		return gateway.AuthorizeSerialStep(context.Background(), 31, 42, strings.Repeat("a", 64), 2, strings.Repeat("b", 64))
	}
	if err := call(); err != nil {
		t.Fatal(err)
	}
	if err := call(); status.Code(err) != codes.PermissionDenied {
		t.Fatal("denial ignored", err)
	}
}

func TestSerialAuthorizationRejectsMalformedIdentityBeforeRPC(t *testing.T) {
	gateway := testRunnerGateway(t, &serialAuthorizationServer{testing: t})
	for _, mode := range []string{"command", "fence", "position", "upper-position", "plan", "step"} {
		t.Run(mode, func(t *testing.T) {
			command, fence, position := int64(31), int64(42), int32(2)
			plan, step := strings.Repeat("a", 64), strings.Repeat("b", 64)
			switch mode {
			case "command":
				command = 0
			case "fence":
				fence = -1
			case "position":
				position = 0
			case "upper-position":
				position = 101
			case "plan":
				plan = strings.Repeat("A", 64)
			case "step":
				step = ""
			}
			if err := gateway.AuthorizeSerialStep(context.Background(), command, fence, plan, position, step); !errors.Is(err, ErrInvalid) {
				t.Fatal(err)
			}
		})
	}
}
