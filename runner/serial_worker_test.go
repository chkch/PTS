package nativeexecutor

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"net/http"
	"net/http/httptest"
	"net/netip"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/chkch/PTS/runner/runnerpb"
	"google.golang.org/protobuf/types/known/timestamppb"
)

func TestSerialWorkerProcessLifetimeAndClaim(t *testing.T) {
	if os.Getenv("PTS_TEST_RECEIPT_PYTHON") == "" {
		t.Skip("installed platform Python required")
	}
	binary := filepath.Join(t.TempDir(), "lease-supervisor")
	if output, err := exec.Command(filepath.Join(runtime.GOROOT(), "bin", "go"), "build", "-o", binary, "./cmd/lease-supervisor").CombinedOutput(); err != nil {
		t.Fatalf("build supervisor: %v %s", err, output)
	}
	for _, mode := range []string{"success", "row-failure", "lost-ack", "secret", "cancel", "ttl"} {
		t.Run(mode, func(t *testing.T) {
			var traffic, confirmed atomic.Int32
			started := make(chan struct{})
			var once sync.Once
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				count := traffic.Add(1)
				if mode == "secret" && r.Header.Get("Authorization") != "private-pipe-secret" {
					t.Error("Secret missing from actual worker request")
				}
				if mode == "cancel" || mode == "ttl" {
					w.Header().Set("Content-Length", "99")
					w.WriteHeader(200)
					w.(http.Flusher).Flush()
					once.Do(func() { close(started) })
					<-r.Context().Done()
					return
				}
				if mode == "row-failure" {
					fmt.Fprint(w, `invalid-json`)
					return
				}
				if r.URL.Path == "/login" {
					fmt.Fprintf(w, `{"token":"%d"}`, count)
				} else {
					fmt.Fprint(w, `{"ok":true}`)
				}
			}))
			defer server.Close()
			endpoint := netip.MustParseAddrPort(strings.TrimPrefix(server.URL, "http://"))
			origin := strings.Replace(server.URL, "127.0.0.1", "serial.example.test", 1)
			fixtureMode := "full-plan"
			if mode == "secret" {
				fixtureMode = "serial-secret"
			}
			python, fixture := serialTestFixture(t, origin, fixtureMode)
			// Stub only parameter loading; the worker and each isolated transaction are real processes.
			t.Setenv("PTS_POSTGRES_DSN", "private-control-dsn")
			t.Setenv("PTS_RUNNER_DATASET_DSN", "private-data-dsn")
			wrapper := filepath.Join(t.TempDir(), "private-python")
			pythonLiteral, _ := json.Marshal(python)
			script := "#!" + python + "\nimport os,sys\nassert 'PTS_POSTGRES_DSN' not in os.environ\nassert os.environ.get('PTS_RUNNER_DATASET_DSN')=='private-data-dsn'\nif sys.argv[1:]==['-I','-m','pts_platform.datasets.serial_input']:\n sys.stdin.read()\n sys.stdout.write('{\"rows\":[{\"row_index\":0,\"source_row_index\":0,\"data\":{}},{\"row_index\":1,\"source_row_index\":1,\"data\":{}}]}')\nelse:\n os.execv(" + string(pythonLiteral) + ",[" + string(pythonLiteral) + "]+sys.argv[1:])\n"
			if err := os.WriteFile(wrapper, []byte(script), 0700); err != nil {
				t.Fatal(err)
			}
			preparer, _ := NewPlanPreparer(wrapper)
			local, err := NewSupervised(t.TempDir(), binary)
			if err != nil {
				t.Fatal(err)
			}
			defer local.Close(context.Background())
			command := publishedReceiptCommand()
			command.FormalPlan = nil
			command.Lease.Key.ProjectId = "p1"
			command.DatasetInput.Ref.ProjectId = "p1"
			command.DatasetInput.Ref.DatasetId = "data"
			command.DatasetInput.Ref.Version = 1
			command.DatasetInput.EndRow = 2
			command.SerialPlan = &runnerpb.SerialFormalPlan{PlanSha256: fixture.Digest, PlanJson: fixture.Snapshot}
			expiry := time.Now().Add(8 * time.Second)
			if mode == "ttl" {
				expiry = time.Now().Add(900 * time.Millisecond)
			}
			command.Lease.ExpiresAt = timestamppb.New(expiry)
			var failed int64
			hooks := serialExecutionHooks{
				authorize: func(_ context.Context, step *runnerpb.SerialStepIdentity) error {
					if step.GetRevision() != int64(confirmed.Load()) {
						t.Error("worker permission was stale")
					}
					return nil
				},
				lookup: func(context.Context, string, string) ([]netip.Addr, error) { return []netip.Addr{endpoint.Addr()}, nil },
				secrets: func(context.Context, *runnerpb.SerialStepIdentity, []runtimeSecretReference) ([]runtimeSecretValue, error) {
					return []runtimeSecretValue{{runtimeSecretReference{"key", 1}, "private-pipe-secret"}}, nil
				},
				confirm: func(_ context.Context, step *runnerpb.SerialStepIdentity, success bool) (*runnerpb.SerialProgress, error) {
					n := confirmed.Add(1)
					if mode == "lost-ack" {
						return nil, ErrInvalid
					}
					row, number := step.GetRowIndex(), step.GetStepNumber()+1
					if !success || step.GetStepNumber() == 2 {
						row++
						number = 1
					}
					if !success {
						failed++
					}
					return &runnerpb.SerialProgress{RowIndex: row, StepNumber: number, Revision: int64(n), FailedTransactions: failed, Complete: row == 2}, nil
				},
			}
			ctx, cancel := context.WithTimeout(context.Background(), 7*time.Second)
			defer cancel()
			if mode == "cancel" {
				go func() {
					select {
					case <-started:
						cancel()
					case <-ctx.Done():
					}
				}()
			}
			state, result, samples, err := local.superviseSerialRows(ctx, command, preparer, map[string][]netip.AddrPort{origin: {endpoint}}, hooks)
			switch mode {
			case "success", "secret":
				if err != nil || state != Completed || result.Transactions != 2 || len(samples) != 4 || traffic.Load() != 4 {
					t.Fatalf("worker incomplete: %s %+v samples=%d traffic=%d err=%v", state, result, len(samples), traffic.Load(), err)
				}
			case "row-failure":
				if err != nil || state != Completed || result.FailedTransactions != 2 || len(samples) != 2 || traffic.Load() != 2 {
					t.Fatalf("row failure handling: %s %+v %v", state, result, err)
				}
			case "lost-ack":
				if err == nil || state == Completed || traffic.Load() != 1 {
					t.Fatalf("lost ACK continued: %s traffic=%d %v", state, traffic.Load(), err)
				}
			case "cancel":
				if err == nil || state == Completed || traffic.Load() != 1 {
					t.Fatalf("cancel did not stop worker: %s %d %v", state, traffic.Load(), err)
				}
			case "ttl":
				if state != Expired || traffic.Load() != 1 {
					t.Fatalf("hard TTL not enforced: %s traffic=%d %v", state, traffic.Load(), err)
				}
			}
			_, _, _, err = local.superviseSerialRows(context.Background(), command, preparer, map[string][]netip.AddrPort{origin: {endpoint}}, hooks)
			if !errors.Is(err, ErrConflict) && mode != "ttl" {
				t.Fatalf("claimed worker restarted: %v", err)
			}
		})
	}
}

func TestSerialIPCBoundsAndWorstSecretEncoding(t *testing.T) {
	var buffer bytes.Buffer
	reply := serialWorkerReply{Allowed: true}
	for i := range 64 {
		reply.Secrets = append(reply.Secrets, runtimeSecretValue{runtimeSecretReference{fmt.Sprintf("key%d", i), 1}, strings.Repeat("<", 8192)})
	}
	if err := json.NewEncoder(&buffer).Encode(reply); err != nil {
		t.Fatal(err)
	}
	if buffer.Len() > maxSerialReplyBytes || buffer.Len() < 3*1024*1024 {
		t.Fatal("unexpected worst Secret frame budget")
	}
	var decoded serialWorkerReply
	if err := newSerialIPC(&buffer).read(&decoded, maxSerialReplyBytes); err != nil || len(decoded.Secrets) != 64 {
		t.Fatal("valid bounded Secret frame rejected", err)
	}
	for _, value := range []string{`{"Allowed":true,"Allowed":false}`, `{"foreign":true}`, `{"Allowed":true,"pad":"` + strings.Repeat("a", maxSerialRequestBytes) + `"}`} {
		var result serialWorkerReply
		if err := newSerialIPC(bytes.NewBufferString(value+"\n")).read(&result, maxSerialRequestBytes); err == nil {
			t.Fatal("invalid private frame accepted")
		}
	}
}

func TestSerialWorkerParentBoundsControlDeadlineToLease(t *testing.T) {
	parent, child := net.Pipe()
	defer parent.Close()
	defer child.Close()
	command := serialClaimFixture()
	deadline := time.Now().Add(3 * time.Second)
	command.Lease.ExpiresAt = timestamppb.New(deadline)
	checked := false
	done := make(chan error, 1)
	go func() {
		var samples []httpSample
		var result serialExecutionResult
		done <- serveSerialWorker(context.Background(), parent, serialWorkerInput{}, command, serialExecutionHooks{
			authorize: func(ctx context.Context, _ *runnerpb.SerialStepIdentity) error {
				actual, ok := ctx.Deadline()
				checked = ok && actual.Equal(deadline)
				return ErrInvalid
			},
		}, &samples, &result)
	}()
	pipe := newSerialIPC(child)
	var config serialWorkerInput
	if err := pipe.read(&config, maxSerialInputBytes); err != nil {
		t.Fatal(err)
	}
	row, revision := int64(0), int64(0)
	identity := &runnerpb.SerialStepIdentity{PlanSha256: command.GetSerialPlan().GetPlanSha256(), StepNumber: 1, StepSha256: strings.Repeat("b", 64), RowIndex: &row, Revision: &revision}
	if err := pipe.writer.Encode(serialWorkerRequest{Operation: "authorize", Deadline: time.Now().Add(24 * time.Hour), Step: identity}); err != nil {
		t.Fatal(err)
	}
	var reply serialWorkerReply
	if err := pipe.read(&reply, maxSerialReplyBytes); err != nil || reply.Allowed {
		t.Fatalf("authorization denial lost: %v", err)
	}
	if err := <-done; err == nil || !checked {
		t.Fatalf("parent accepted extended deadline: checked=%v err=%v", checked, err)
	}
}
