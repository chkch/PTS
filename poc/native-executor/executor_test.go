package nativeexecutor

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"testing"
	"time"
)

func newTestExecutor(t *testing.T) *Executor {
	t.Helper()
	e, err := New(filepath.Join(t.TempDir(), "runs"))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
		defer cancel()
		if err := e.Close(ctx); err != nil {
			t.Error(err)
		}
	})
	return e
}

func spec(id, script string, ttl time.Duration) Spec {
	return Spec{RunID: id, Executable: "/bin/sh", Args: []string{"-c", script},
		LeaseDeadline: time.Now().Add(ttl), FencingToken: 7, Revision: 1}
}

func wait(t *testing.T, e *Executor, id string) Status {
	t.Helper()
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	s, err := e.Wait(ctx, id)
	if err != nil {
		t.Fatal(err)
	}
	return s
}

func TestPrepareStartAndNormalExit(t *testing.T) {
	e := newTestExecutor(t)
	if err := e.Prepare(spec("normal", "exit 0", time.Second)); err != nil {
		t.Fatal(err)
	}
	status, err := e.Status("normal")
	if err != nil || status.State != Prepared {
		t.Fatalf("%+v %v", status, err)
	}
	if err := e.Start("normal", 7); err != nil {
		t.Fatal(err)
	}
	if got := wait(t, e, "normal"); got.State != Completed || got.ExitCode != 0 {
		t.Fatalf("unexpected final status %+v", got)
	}
	if err := e.Prepare(spec("normal", "exit 0", time.Second)); !errors.Is(err, ErrConflict) {
		t.Fatalf("duplicate run ID: %v", err)
	}
}

func TestLeaseExpiryAndRenewalFencing(t *testing.T) {
	e := newTestExecutor(t)
	if err := e.Prepare(spec("lease", "sleep 10", 120*time.Millisecond)); err != nil {
		t.Fatal(err)
	}
	if err := e.Start("lease", 7); err != nil {
		t.Fatal(err)
	}
	if err := e.RenewLease("lease", 6, 2, time.Now().Add(time.Second)); !errors.Is(err, ErrStale) {
		t.Fatal(err)
	}
	if err := e.RenewLease("lease", 7, 1, time.Now().Add(time.Second)); !errors.Is(err, ErrStale) {
		t.Fatal(err)
	}
	if err := e.RenewLease("lease", 7, 2, time.Now().Add(180*time.Millisecond)); err != nil {
		t.Fatal(err)
	}
	if got := wait(t, e, "lease"); got.State != Expired {
		t.Fatalf("unexpected status %+v", got)
	}
	if err := e.RenewLease("lease", 7, 3, time.Now().Add(time.Second)); !errors.Is(err, ErrTerminal) {
		t.Fatal(err)
	}
}

func TestStopKillsTermIgnoringDescendantAndScrubsEnvironment(t *testing.T) {
	e := newTestExecutor(t)
	marker := filepath.Join(t.TempDir(), "heartbeat")
	t.Setenv("PTS_PARENT_SECRET", "private-parent-value")
	// The child ignores TERM and keeps writing until the executor kills its process group.
	script := `test -z "$PTS_PARENT_SECRET" || exit 4; (trap '' TERM; while :; do echo tick >> "$1"; sleep .02; done) & wait`
	s := spec("stop", script, 2*time.Second)
	s.Args = []string{"-c", script, "sh", marker}
	if err := e.Prepare(s); err != nil {
		t.Fatal(err)
	}
	if err := e.Start("stop", 7); err != nil {
		t.Fatal(err)
	}
	deadline := time.Now().Add(time.Second)
	for {
		if _, err := os.Stat(marker); err == nil {
			break
		}
		if time.Now().After(deadline) {
			t.Fatal("child did not start")
		}
		time.Sleep(10 * time.Millisecond)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
	defer cancel()
	if err := e.Stop(ctx, "stop", 6); !errors.Is(err, ErrStale) {
		t.Fatal(err)
	}
	if err := e.Stop(ctx, "stop", 7); err != nil {
		t.Fatal(err)
	}
	if got := wait(t, e, "stop"); got.State != Stopped {
		t.Fatalf("unexpected status %+v", got)
	}
	before, _ := os.ReadFile(marker)
	time.Sleep(80 * time.Millisecond)
	after, _ := os.ReadFile(marker)
	if len(after) != len(before) {
		t.Fatal("descendant continued after stop")
	}
	if _, err := os.Stat(filepath.Join(e.Root(), "stop", "stdout.log")); !os.IsNotExist(err) {
		t.Fatal("native executor must not persist output")
	}
}

func TestInvalidSpecAndUnsupportedUpdate(t *testing.T) {
	e := newTestExecutor(t)
	bad := spec("bad/id", "exit 0", time.Second)
	if err := e.Prepare(bad); !errors.Is(err, ErrInvalid) {
		t.Fatal(err)
	}
	bad = spec("bad", "exit 0", 31*time.Second)
	if err := e.Prepare(bad); !errors.Is(err, ErrInvalid) {
		t.Fatal(err)
	}
	bad = spec("bad", "exit 0", time.Second)
	bad.Executable = "sh"
	if err := e.Prepare(bad); !errors.Is(err, ErrInvalid) {
		t.Fatal(err)
	}
	if err := e.UpdateWorkload("none", 7, 2); !errors.Is(err, ErrUnsupported) {
		t.Fatal(err)
	}
}

func TestCloseStopsEveryRunAndDisallowsNewWork(t *testing.T) {
	e := newTestExecutor(t)
	for _, id := range []string{"one", "two"} {
		if err := e.Prepare(spec(id, "sleep 10", 2*time.Second)); err != nil {
			t.Fatal(err)
		}
		if err := e.Start(id, 7); err != nil {
			t.Fatal(err)
		}
	}
	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
	defer cancel()
	if err := e.Close(ctx); err != nil {
		t.Fatal(err)
	}
	for _, id := range []string{"one", "two"} {
		if got := wait(t, e, id); got.State != Stopped {
			t.Fatalf("%s: %+v", id, got)
		}
	}
	if err := e.Prepare(spec("third", "exit 0", time.Second)); !errors.Is(err, ErrTerminal) {
		t.Fatal(err)
	}
}

func TestLeaseExpiryStopsTermIgnoringDescendant(t *testing.T) {
	e := newTestExecutor(t)
	marker := filepath.Join(t.TempDir(), "expired-heartbeat")
	script := `(trap '' TERM; while :; do echo tick >> "$1"; sleep .02; done) & wait`
	s := spec("expiry-child", script, 220*time.Millisecond)
	s.Args = []string{"-c", script, "sh", marker}
	if err := e.Prepare(s); err != nil {
		t.Fatal(err)
	}
	if err := e.Start(s.RunID, 7); err != nil {
		t.Fatal(err)
	}
	if got := wait(t, e, s.RunID); got.State != Expired {
		t.Fatal(got)
	}
	before, err := os.ReadFile(marker)
	if err != nil || len(before) == 0 {
		t.Fatal("child made no requests before expiry", err)
	}
	time.Sleep(80 * time.Millisecond)
	after, _ := os.ReadFile(marker)
	if len(after) != len(before) {
		t.Fatal("child survived lease expiry")
	}
}

func TestExpiredBeforeStartNeverLaunches(t *testing.T) {
	e := newTestExecutor(t)
	marker := filepath.Join(t.TempDir(), "must-not-exist")
	s := spec("before-start", "touch \"$1\"", 20*time.Millisecond)
	s.Args = []string{"-c", "touch \"$1\"", "sh", marker}
	if err := e.Prepare(s); err != nil {
		t.Fatal(err)
	}
	time.Sleep(30 * time.Millisecond)
	if err := e.Start(s.RunID, 7); !errors.Is(err, ErrTerminal) {
		t.Fatal(err)
	}
	if got := wait(t, e, s.RunID); got.State != Expired {
		t.Fatal(got)
	}
	if _, err := os.Stat(marker); !os.IsNotExist(err) {
		t.Fatal("expired work launched")
	}
}

func TestStartFailureIsTerminal(t *testing.T) {
	e := newTestExecutor(t)
	executable := filepath.Join(t.TempDir(), "temporary.sh")
	if err := os.WriteFile(executable, []byte("#!/bin/sh\nexit 0\n"), 0700); err != nil {
		t.Fatal(err)
	}
	s := spec("vanished", "", time.Second)
	s.Executable = executable
	s.Args = nil
	if err := e.Prepare(s); err != nil {
		t.Fatal(err)
	}
	if err := os.Remove(executable); err != nil {
		t.Fatal(err)
	}
	if err := e.Start(s.RunID, 7); !errors.Is(err, ErrStart) {
		t.Fatal(err)
	}
	if got := wait(t, e, s.RunID); got.State != Failed {
		t.Fatal(got)
	}
}

func TestCloseAttemptsAllRunsEvenWhenCallerCanceled(t *testing.T) {
	e := newTestExecutor(t)
	for _, id := range []string{"a", "b"} {
		if err := e.Prepare(spec(id, "sleep 10", 5*time.Second)); err != nil {
			t.Fatal(err)
		}
		if err := e.Start(id, 7); err != nil {
			t.Fatal(err)
		}
	}
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	_ = e.Close(ctx)
	for _, id := range []string{"a", "b"} {
		if got := wait(t, e, id); got.State != Stopped {
			t.Fatalf("%s: %+v", id, got)
		}
	}
}
