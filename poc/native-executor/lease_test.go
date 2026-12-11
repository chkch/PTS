package nativeexecutor

import (
	"context"
	"errors"
	"path/filepath"
	"testing"
	"time"
)

func TestLedgerLeaseStartsAtRevisionZero(t *testing.T) {
	executor, err := New(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	defer executor.Close(ctx)

	spec := Spec{
		Executable: "/bin/sleep", Args: []string{"30"},
		FencingToken: 42, LeaseDeadline: time.Now().Add(10 * time.Second),
	}
	standalone := spec
	standalone.RunID = "standalone"
	if err := executor.Prepare(standalone); !errors.Is(err, ErrInvalid) {
		t.Fatalf("standalone revision zero = %v", err)
	}
	id, err := executor.PrepareLease(spec)
	if err != nil {
		t.Fatal(err)
	}
	if status, err := executor.Status(id); err != nil || status.Revision != 0 {
		t.Fatalf("initial revision = %+v, %v", status, err)
	}
	if err := executor.Start(id, spec.FencingToken); err != nil {
		t.Fatal(err)
	}
	deadline := spec.LeaseDeadline.Add(time.Second)
	if err := executor.RenewLease(id, spec.FencingToken, 0, deadline); !errors.Is(err, ErrStale) {
		t.Fatalf("replayed initial revision = %v", err)
	}
	if err := executor.RenewLease(id, spec.FencingToken, 1, deadline); err != nil {
		t.Fatal(err)
	}
	if status, err := executor.Status(id); err != nil || status.Revision != 1 {
		t.Fatalf("first renewal = %+v, %v", status, err)
	}
}

func TestLeaseStopConfirmationIsFencedAndRepeatable(t *testing.T) {
	executor, err := New(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	defer executor.Close(ctx)

	id, err := executor.PrepareLease(Spec{
		Executable: "/bin/sleep", Args: []string{"30"},
		FencingToken: 42, Revision: 1, LeaseDeadline: time.Now().Add(10 * time.Second),
	})
	if err != nil {
		t.Fatal(err)
	}
	if err := executor.Start(id, 42); err != nil {
		t.Fatal(err)
	}
	if _, err := executor.ConfirmLeaseStopped(ctx, 42); !errors.Is(err, ErrLeaseUnconfirmed) {
		t.Fatalf("reconciled a running lease: %v", err)
	}
	if _, err := executor.StopLease(ctx, 41); !errors.Is(err, ErrNotFound) {
		t.Fatalf("old token could stop the current task: %v", err)
	}

	for range 2 {
		confirmation, err := executor.StopLease(ctx, 42)
		if err != nil || confirmation.FencingToken != 42 {
			t.Fatalf("stop confirmation = %+v, %v", confirmation, err)
		}
	}
	confirmation, err := executor.ConfirmLeaseStopped(ctx, 42)
	if err != nil || confirmation.FencingToken != 42 {
		t.Fatalf("reconciled confirmation = %+v, %v", confirmation, err)
	}
}

func TestLeaseReconciliationWaitsForLocalTTLAndNeverConfirmsMissingRun(t *testing.T) {
	root := filepath.Join(t.TempDir(), "executor")
	executor, err := New(root)
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	defer executor.Close(ctx)

	id, err := executor.PrepareLease(Spec{
		Executable: "/bin/sleep", Args: []string{"30"},
		FencingToken: 19, Revision: 1, LeaseDeadline: time.Now().Add(300 * time.Millisecond),
	})
	if err != nil {
		t.Fatal(err)
	}
	if err := executor.Start(id, 19); err != nil {
		t.Fatal(err)
	}
	restarted, err := New(root)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := restarted.ConfirmLeaseStopped(ctx, 19); !errors.Is(err, ErrNotFound) {
		t.Fatalf("restart confirmed an unknown process: %v", err)
	}
	if _, err := restarted.StopLease(ctx, 19); !errors.Is(err, ErrNotFound) {
		t.Fatalf("restart stopped an unknown process: %v", err)
	}

	status, err := executor.Wait(ctx, id)
	if err != nil || status.State != Expired {
		t.Fatalf("local TTL status = %+v, %v", status, err)
	}
	if confirmation, err := executor.ConfirmLeaseStopped(ctx, 19); err != nil ||
		confirmation.FencingToken != 19 {
		t.Fatalf("expired confirmation = %+v, %v", confirmation, err)
	}
}
