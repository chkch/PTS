package nativeexecutor

import (
	"context"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"syscall"
	"testing"
	"time"
)

func TestSupervisedExecutorLifecycle(t *testing.T) {
	binary := filepath.Join(t.TempDir(), "lease-supervisor")
	build := exec.Command(filepath.Join(runtime.GOROOT(), "bin", "go"),
		"build", "-o", binary, "./cmd/lease-supervisor")
	if out, err := build.CombinedOutput(); err != nil {
		t.Fatalf("build supervisor: %v\n%s", err, out)
	}

	t.Run("launch, natural exit and TTL", func(t *testing.T) {
		executor, err := NewSupervised(t.TempDir(), binary)
		if err != nil {
			t.Fatal(err)
		}
		ctx, cancel := context.WithTimeout(context.Background(), 8*time.Second)
		defer cancel()
		defer executor.Close(ctx)
		for _, example := range []struct {
			id, command string
			state       State
			code        int
			ttl         time.Duration
		}{
			{"success", "sleep 30 & printf '%s' $! > background.pid; exit 0", Completed, 0, 4 * time.Second},
			{"failed", "exit 7", Failed, 7, 4 * time.Second},
			{"expires", "trap 'printf expired > term-observed' TERM; sleep 30 & wait $!",
				Expired, -1, 700 * time.Millisecond},
		} {
			spec := Spec{RunID: example.id, Executable: "/bin/sh", Args: []string{"-c", example.command},
				FencingToken: 1, Revision: 1, LeaseDeadline: time.Now().Add(example.ttl)}
			if err := executor.Prepare(spec); err != nil {
				t.Fatal(err)
			}
			if err := executor.Start(spec.RunID, spec.FencingToken); err != nil {
				t.Fatal(err)
			}
			result, err := executor.Wait(ctx, spec.RunID)
			if err != nil || result.State != example.state || result.ExitCode != example.code {
				t.Fatalf("%s: state=%+v, err=%v", spec.RunID, result, err)
			}
			if example.id == "success" {
				child := readProcessIDs(t, filepath.Join(executor.Root(), spec.RunID, "background.pid"), 1)
				assertProcessesStopped(t, child)
			}
			if example.id == "expires" {
				_, err := os.Stat(filepath.Join(executor.Root(), spec.RunID, "term-observed"))
				if !errors.Is(err, os.ErrNotExist) {
					t.Fatalf("workload got grace after the hard deadline: %v", err)
				}
			}
		}

		invalid := filepath.Join(t.TempDir(), "invalid-executable")
		if err := os.WriteFile(invalid, []byte("invalid binary"), 0700); err != nil {
			t.Fatal(err)
		}
		spec := Spec{RunID: "start-failure", Executable: invalid, FencingToken: 1, Revision: 1,
			LeaseDeadline: time.Now().Add(4 * time.Second)}
		if err := executor.Prepare(spec); err != nil {
			t.Fatal(err)
		}
		if err := executor.Start(spec.RunID, spec.FencingToken); !errors.Is(err, ErrStart) {
			t.Fatalf("invalid engine start = %v", err)
		}
	})

	for _, renew := range []bool{false, true} {
		name := "Runner receives SIGKILL"
		if renew {
			name = "paused Runner honors acknowledged renewal"
		}
		t.Run(name, func(t *testing.T) {
			root := t.TempDir()
			pidFile := filepath.Join(root, "job-pids")
			testBinary, err := os.Executable()
			if err != nil {
				t.Fatal(err)
			}
			runner := exec.Command(testBinary, "-test.run=^TestCrashableRunnerProcess$")
			runner.Env = append(os.Environ(), "PTS_TEST_SUPERVISOR_PATH="+binary,
				"PTS_TEST_EXECUTOR_ROOT="+root, "PTS_TEST_JOB_PIDS="+pidFile)
			if renew {
				runner.Env = append(runner.Env, "PTS_TEST_RENEW_LEASE=1")
			}
			runner.Stdout, runner.Stderr = os.Stdout, os.Stderr
			if err := runner.Start(); err != nil {
				t.Fatal(err)
			}
			waited := false
			t.Cleanup(func() {
				if !waited {
					_ = runner.Process.Kill()
					_ = runner.Wait()
				}
			})
			processes := readProcessIDs(t, pidFile, 2)
			group, err := syscall.Getpgid(processes[0])
			if err != nil {
				t.Fatal(err)
			}
			t.Cleanup(func() {
				if processActive(processes[0]) || processActive(processes[1]) {
					killGroup(group, syscall.SIGKILL)
				}
			})
			for _, pid := range append(processes, group) {
				if !processActive(pid) {
					t.Fatalf("process %d was not active when injecting the crash", pid)
				}
			}
			if renew {
				deadlines := readRenewalDeadlines(t, root)
				if err := runner.Process.Signal(syscall.SIGSTOP); err != nil {
					t.Fatal(err)
				}
				time.Sleep(time.Until(deadlines[0].Add(150 * time.Millisecond)))
				for _, pid := range processes {
					if !processActive(pid) {
						t.Fatalf("process %d stopped at original deadline after renewal", pid)
					}
				}
				time.Sleep(time.Until(deadlines[1].Add(500 * time.Millisecond)))
				for _, pid := range append(processes, group) {
					if processActive(pid) {
						t.Fatalf("process %d survived renewed deadline with Runner paused", pid)
					}
				}
				if err := runner.Process.Signal(syscall.SIGCONT); err != nil {
					t.Fatal(err)
				}
				err := runner.Wait()
				waited = true
				if err != nil {
					t.Fatal(err)
				}
				return
			}
			if err := runner.Process.Kill(); err != nil {
				t.Fatal(err)
			}
			_ = runner.Wait()
			waited = true

			assertProcessesStopped(t, append(processes, group))
			restarted, err := NewSupervised(root, binary)
			if err != nil {
				t.Fatal(err)
			}
			if _, err := restarted.ConfirmLeaseStopped(context.Background(), 19); !errors.Is(err, ErrNotFound) {
				t.Fatalf("restart confirmed a lease without local evidence: %v", err)
			}
		})
	}
}

func TestCrashableRunnerProcess(t *testing.T) {
	binary := os.Getenv("PTS_TEST_SUPERVISOR_PATH")
	if binary == "" {
		t.Skip("subprocess fixture")
	}
	executor, err := NewSupervised(os.Getenv("PTS_TEST_EXECUTOR_ROOT"), binary)
	if err != nil {
		t.Fatal(err)
	}
	renew := os.Getenv("PTS_TEST_RENEW_LEASE") != ""
	deadline := time.Now().Add(15 * time.Second)
	if renew {
		deadline = time.Now().Add(2 * time.Second)
	}
	id, err := executor.PrepareLease(Spec{
		Executable: "/bin/sh", Args: []string{"-c",
			"trap '' TERM; sleep 30 & p=$!; printf '%s %s' \"$$\" \"$p\" > \"$1\"; wait \"$p\"",
			"fixture", os.Getenv("PTS_TEST_JOB_PIDS")},
		FencingToken: 19, Revision: 1, LeaseDeadline: deadline,
	})
	if err != nil {
		t.Fatal(err)
	}
	if err := executor.Start(id, 19); err != nil {
		t.Fatal(err)
	}
	if renew {
		extended := deadline.Add(2 * time.Second)
		if err := executor.RenewLease(id, 18, 2, extended); !errors.Is(err, ErrStale) {
			t.Fatalf("wrong fence renewal = %v", err)
		}
		if err := executor.RenewLease(id, 19, 2, extended); err != nil {
			t.Fatal(err)
		}
		if err := executor.RenewLease(id, 19, 2, extended.Add(time.Second)); !errors.Is(err, ErrStale) {
			t.Fatalf("duplicate revision renewal = %v", err)
		}
		body := fmt.Sprintf("%d %d", deadline.UnixNano(), extended.UnixNano())
		if err := os.WriteFile(filepath.Join(executor.Root(), "renewed"), []byte(body), 0600); err != nil {
			t.Fatal(err)
		}
	}
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	status, err := executor.Wait(ctx, id)
	if err != nil || status.State != Expired || (renew && status.Revision != 2) {
		t.Fatalf("final status=%+v, err=%v", status, err)
	}
}

func readRenewalDeadlines(t *testing.T, root string) [2]time.Time {
	t.Helper()
	for limit := time.Now().Add(5 * time.Second); time.Now().Before(limit); {
		body, err := os.ReadFile(filepath.Join(root, "renewed"))
		if err == nil {
			var original, extended int64
			if _, err := fmt.Sscan(string(body), &original, &extended); err == nil {
				return [2]time.Time{time.Unix(0, original), time.Unix(0, extended)}
			}
		}
		time.Sleep(10 * time.Millisecond)
	}
	t.Fatal("Runner did not report a successful renewal")
	return [2]time.Time{}
}

func readProcessIDs(t *testing.T, path string, count int) []int {
	t.Helper()
	for deadline := time.Now().Add(5 * time.Second); time.Now().Before(deadline); {
		body, err := os.ReadFile(path)
		if err == nil {
			fields := strings.Fields(string(body))
			pids := make([]int, 0, count)
			for _, field := range fields {
				var pid int
				if _, err := fmt.Sscan(field, &pid); err == nil && pid > 1 {
					pids = append(pids, pid)
				}
			}
			if len(pids) == count {
				return pids
			}
		}
		time.Sleep(10 * time.Millisecond)
	}
	t.Fatalf("missing process IDs in %s", path)
	return nil
}

func processActive(pid int) bool {
	out, err := exec.Command("ps", "-o", "stat=", "-p", fmt.Sprint(pid)).Output()
	return err == nil && !strings.HasPrefix(strings.TrimSpace(string(out)), "Z")
}

func assertProcessesStopped(t *testing.T, pids []int) {
	t.Helper()
	for _, pid := range pids {
		deadline := time.Now().Add(3 * time.Second)
		for time.Now().Before(deadline) && processActive(pid) {
			time.Sleep(10 * time.Millisecond)
		}
		if processActive(pid) {
			t.Fatalf("process %d is still active", pid)
		}
	}
}
