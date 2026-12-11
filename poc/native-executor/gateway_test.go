package nativeexecutor

import (
	"context"
	"net"
	"reflect"
	"sync"
	"testing"
	"time"

	"github.com/chkch/PTS/poc/native-executor/runnerpb"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/credentials/insecure"
	"google.golang.org/grpc/status"
	"google.golang.org/grpc/test/bufconn"
	"google.golang.org/protobuf/types/known/emptypb"
)

type reconciliationServer struct {
	runnerpb.UnimplementedRunnerGatewayServer
	mu            sync.Mutex
	registrations int
	confirmations []int64
}

func (s *reconciliationServer) Register(
	_ context.Context, request *runnerpb.RegisterRequest,
) (*runnerpb.RegisterResponse, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.registrations++
	return &runnerpb.RegisterResponse{RunnerId: request.GetNodeId()}, nil
}

func (s *reconciliationServer) ListOpenLeases(
	_ context.Context, page *runnerpb.ListOpenLeasesRequest,
) (*runnerpb.ListOpenLeasesResponse, error) {
	key := &runnerpb.LeaseKey{ProjectId: "p", RunId: "run", ShardId: "s", Attempt: 1}
	if page.GetAfterFencingToken() == 0 {
		return &runnerpb.ListOpenLeasesResponse{
			Leases:                []*runnerpb.OpenLease{{Key: key, FencingToken: 1}},
			NextAfterFencingToken: 1,
		}, nil
	}
	if page.GetAfterFencingToken() != 1 {
		return nil, status.Error(codes.InvalidArgument, "unexpected cursor")
	}
	return &runnerpb.ListOpenLeasesResponse{
		Leases: []*runnerpb.OpenLease{{Key: key, FencingToken: 2}, {Key: key, FencingToken: 3}},
	}, nil
}

func (s *reconciliationServer) ConfirmStopped(
	_ context.Context, request *runnerpb.ConfirmStoppedRequest,
) (*emptypb.Empty, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if request.GetKey().GetAttempt() != 1 || request.GetKey().GetProjectId() != "p" {
		return nil, status.Error(codes.InvalidArgument, "incorrect lease key")
	}
	s.confirmations = append(s.confirmations, request.GetFencingToken())
	if len(s.confirmations) == 1 {
		return nil, status.Error(codes.Unavailable, "retry after reconnect")
	}
	return &emptypb.Empty{}, nil
}

func TestGatewayReconciliationRequiresLocalTerminationEvidence(t *testing.T) {
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()

	local, err := New(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	defer local.Close(ctx)
	restarted, err := New(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	defer restarted.Close(ctx)
	for _, token := range []uint64{1, 3} {
		id, err := local.PrepareLease(Spec{
			Executable: "/bin/sleep", Args: []string{"30"}, FencingToken: token, Revision: 1,
			LeaseDeadline: time.Now().Add(20 * time.Second),
		})
		if err != nil {
			t.Fatal(err)
		}
		if err := local.Start(id, token); err != nil {
			t.Fatal(err)
		}
	}
	if _, err := local.StopLease(ctx, 3); err != nil {
		t.Fatal(err)
	}

	service := &reconciliationServer{}
	listener := bufconn.Listen(1024 * 1024)
	server := grpc.NewServer()
	runnerpb.RegisterRunnerGatewayServer(server, service)
	go server.Serve(listener)
	defer server.Stop()
	connection, err := grpc.NewClient(
		"passthrough:///gateway",
		grpc.WithContextDialer(func(ctx context.Context, _ string) (net.Conn, error) {
			return listener.DialContext(ctx)
		}),
		grpc.WithTransportCredentials(insecure.NewCredentials()),
	)
	if err != nil {
		t.Fatal(err)
	}
	defer connection.Close()
	gateway := &RunnerGateway{client: runnerpb.NewRunnerGatewayClient(connection)}
	registration := &runnerpb.RegisterRequest{NodeId: "n1", NodeName: "runner", AgentVersion: "1"}
	if err := gateway.Reconcile(ctx, local, registration); status.Code(err) != codes.Unavailable {
		t.Fatalf("confirmation RPC failure = %v", err)
	}
	if err := gateway.Reconcile(ctx, local, registration); err != nil {
		t.Fatal(err)
	}
	if err := gateway.Reconcile(ctx, restarted, registration); err != nil {
		t.Fatal(err)
	}
	service.mu.Lock()
	defer service.mu.Unlock()
	if !reflect.DeepEqual(service.confirmations, []int64{3, 3}) || service.registrations != 3 {
		t.Fatalf("confirmations = %v, registrations = %d", service.confirmations, service.registrations)
	}
}
