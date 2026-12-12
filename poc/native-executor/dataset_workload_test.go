package nativeexecutor

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
	"time"

	"github.com/chkch/PTS/poc/native-executor/runnerpb"
	"google.golang.org/protobuf/types/known/timestamppb"
)

func TestDatasetWorkloadSupervised(t *testing.T) {
	binary := filepath.Join(t.TempDir(), "lease-supervisor")
	build := exec.Command(filepath.Join(runtime.GOROOT(), "bin", "go"), "build", "-o", binary, "./cmd/lease-supervisor")
	if out, err := build.CombinedOutput(); err != nil {
		t.Fatalf("build supervisor: %v\n%s", err, out)
	}
	for _, action := range []string{"stop_run", "stop_chain"} {
		t.Run(action, func(t *testing.T) {
			root := t.TempDir()
			local, err := NewSupervised(root, binary)
			if err != nil {
				t.Fatal(err)
			}
			ctx, cancel := context.WithTimeout(context.Background(), 8*time.Second)
			defer cancel()
			defer local.Close(ctx)
			preparer := &DatasetPreparer{load: func(context.Context, *runnerpb.RunnerCommand) (datasetRows, error) {
				return datasetRows{Columns: []string{"id"}, Rows: []DatasetRow{
					{Index: 8, Values: []json.RawMessage{json.RawMessage("9007199254740993")}},
				}}, nil
			}}
			plain, err := New(t.TempDir())
			if err != nil {
				t.Fatal(err)
			}
			if _, err := NewDatasetWorkload(plain, preparer, "/bin/sh"); !errors.Is(err, ErrInvalid) {
				t.Fatalf("unsupervised workload: %v", err)
			}
			workload, err := NewDatasetWorkload(local, preparer, "/bin/sh", "-c", "cat >> received")
			if err != nil {
				t.Fatal(err)
			}
			digest := strings.Repeat("a", 64)
			command := &runnerpb.RunnerCommand{
				CommandId: 1, NoticeType: runnerpb.LeaseNoticeType_LEASE_NOTICE_TYPE_RESERVED,
				Lease: &runnerpb.OpenLease{
					Key:          &runnerpb.LeaseKey{ProjectId: "p", RunId: "r", ShardId: "s", Attempt: 1},
					FencingToken: 7, ExpiresAt: timestamppb.New(time.Now().Add(7 * time.Second)),
				},
				DatasetInput: &runnerpb.DatasetInput{
					Ref: &runnerpb.DatasetReference{ProjectId: "p", DatasetId: "d", Version: 1,
						ContentSha256: digest, SchemaSha256: digest},
					StartRow: 8, EndRow: 9,
					ReadPolicy: &runnerpb.DatasetReadPolicy{Mode: "unique", Exhaustion: action, Order: "sequential"},
				},
			}
			if err := workload.Handle(ctx, command); err != nil {
				t.Fatal(err)
			}
			status, err := local.Wait(ctx, leaseRunID(7))
			if err != nil || status.State != Completed || status.DatasetExhaustion != action {
				t.Fatalf("workload status = %+v, %v", status, err)
			}
			if err := workload.Handle(ctx, command); err != nil {
				t.Fatal(err)
			}
			got, err := os.ReadFile(filepath.Join(root, leaseRunID(7), "received"))
			want := "{\"columns\":[\"id\"]}\n{\"index\":8,\"values\":[9007199254740993]}\n{\"exhaustion\":\"" + action + "\"}\n"
			if err != nil || string(got) != want {
				t.Fatalf("workload input = %q, %v", got, err)
			}
			restarted, err := NewSupervised(root, binary)
			if err != nil {
				t.Fatal(err)
			}
			if _, err := restarted.ConfirmLeaseStopped(ctx, 7); !errors.Is(err, ErrNotFound) {
				t.Fatalf("work directory was treated as stop evidence: %v", err)
			}
			fresh := &DatasetPreparer{load: preparer.load}
			replayed, err := NewDatasetWorkload(restarted, fresh, "/bin/sh", "-c", "cat >> received")
			if err != nil {
				t.Fatal(err)
			}
			if err := replayed.Handle(ctx, command); !errors.Is(err, ErrConflict) {
				t.Fatalf("restarted workload accepted prior fence: %v", err)
			}
			command.CommandId++
			command.Lease.FencingToken++
			invalid := filepath.Join(root, "invalid")
			if err := os.WriteFile(invalid, []byte("invalid executable"), 0700); err != nil {
				t.Fatal(err)
			}
			broken, err := NewDatasetWorkload(local, preparer, invalid)
			if err != nil {
				t.Fatal(err)
			}
			for range 2 {
				if err := broken.Handle(ctx, command); !errors.Is(err, ErrStart) {
					t.Fatalf("startup failure acknowledged: %v", err)
				}
			}
		})
	}

	t.Run("workload exits while input is blocked", func(t *testing.T) {
		local, err := NewSupervised(t.TempDir(), binary)
		if err != nil {
			t.Fatal(err)
		}
		ctx, cancel := context.WithTimeout(context.Background(), 4*time.Second)
		defer cancel()
		defer local.Close(ctx)
		deadline := time.Now().Add(3 * time.Second)
		reader := &DatasetReader{
			command: &runnerpb.RunnerCommand{Lease: &runnerpb.OpenLease{ExpiresAt: timestamppb.New(deadline)}},
			data: datasetRows{Columns: []string{"value"}, Rows: []DatasetRow{
				{Values: []json.RawMessage{json.RawMessage("\"" + strings.Repeat("x", 1<<20) + "\"")}},
			}},
		}
		id, err := local.prepareLease(Spec{Executable: "/bin/sh", Args: []string{"-c", "exit 0"},
			FencingToken: 1, LeaseDeadline: deadline}, reader)
		if err != nil {
			t.Fatal(err)
		}
		if err := local.Start(id, 1); err != nil {
			t.Fatal(err)
		}
		status, err := local.Wait(ctx, id)
		if err != nil || status.State != Failed || status.DatasetExhaustion != "" {
			t.Fatalf("truncated delivery completed: %+v, %v", status, err)
		}
	})
}
