package nativeexecutor

import (
	"context"
	"errors"
	"net/http"
	"net/http/httptest"
	"net/netip"
	"strings"
	"testing"
	"time"

	"github.com/chkch/PTS/poc/native-executor/runnerpb"
	"google.golang.org/protobuf/types/known/timestamppb"
)

func TestFormalHandlerBindsScopeAndDoesNotRepeatClaim(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(http.StatusNoContent)
	}))
	defer server.Close()
	endpoint := netip.MustParseAddrPort(strings.TrimPrefix(server.URL, "http://"))
	command := &runnerpb.RunnerCommand{
		CommandId:  4,
		NoticeType: runnerpb.LeaseNoticeType_LEASE_NOTICE_TYPE_RESERVED,
		Lease: &runnerpb.OpenLease{
			Key:          &runnerpb.LeaseKey{ProjectId: "p", RunId: "r", ShardId: "s", Attempt: 1},
			FencingToken: 1,
			ExpiresAt:    timestamppb.New(time.Now().Add(time.Second)),
		},
		DatasetInput: &runnerpb.DatasetInput{
			Ref: &runnerpb.DatasetReference{
				ProjectId: "p", DatasetId: "d", Version: 1,
				ContentSha256: strings.Repeat("a", 64), SchemaSha256: strings.Repeat("a", 64),
			},
			EndRow:     1,
			ReadPolicy: &runnerpb.DatasetReadPolicy{Mode: "unique", Exhaustion: "stop_run", Order: "sequential"},
		},
		FormalPlan: &runnerpb.FormalPlan{
			PlanSha256: strings.Repeat("b", 64), TargetOrigin: server.URL, SnapshotJson: []byte("{}"),
		},
	}
	local, err := New(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	ctx := context.Background()
	targets := map[string][]netip.AddrPort{server.URL: {endpoint}}
	interrupted := errors.New("interrupted before ACK")
	var captured *TargetClient
	handler := func(_ context.Context, _ *runnerpb.RunnerCommand, target *TargetClient) error {
		captured = target
		return interrupted
	}
	auth := func(context.Context, *runnerpb.AuthorizeConnectionRequest) error {
		t.Error("authorization ran after handler completion")
		return nil
	}
	if err := handleFormalCommand(ctx, local, command, targets, auth, handler); !errors.Is(err, interrupted) {
		t.Fatalf("first handle: %v", err)
	}
	request, err := http.NewRequest(http.MethodGet, server.URL, nil)
	if err != nil {
		t.Fatal(err)
	}
	if response, err := captured.Do(request); !errors.Is(err, context.Canceled) {
		if response != nil {
			response.Body.Close()
		}
		t.Fatalf("escaped handler scope: %v", err)
	}
	restarted, err := New(local.Root())
	if err != nil {
		t.Fatal(err)
	}
	if err := handleFormalCommand(ctx, restarted, command, targets, auth,
		func(context.Context, *runnerpb.RunnerCommand, *TargetClient) error {
			t.Error("replayed an already claimed fence")
			return nil
		}); err != nil {
		t.Fatal(err)
	}
}
