package nativeexecutor

import (
	"context"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"net/netip"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/chkch/PTS/runner/runnerpb"
)

func TestSerialRowsWaitForExactAcknowledgementWithoutRepeatingTraffic(t *testing.T) {
	for _, mode := range []string{"success", "first-failure", "last-failure", "lost-ack", "wrong-row", "wrong-step", "wrong-revision", "premature-complete", "wrong-failures", "revoked", "sample-failure"} {
		t.Run(mode, func(t *testing.T) {
			var traffic, confirmed atomic.Int32
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				count := traffic.Add(1)
				if int32(count-1) > confirmed.Load() {
					t.Error("request started before the previous confirmation")
				}
				if r.URL.Path == "/login" {
					if mode == "first-failure" && count == 1 {
						fmt.Fprint(w, `private-invalid-json`)
						return
					}
					fmt.Fprintf(w, `{"token":"fresh-%d"}`, count)
				} else {
					if mode == "last-failure" && count == 2 {
						fmt.Fprint(w, `{"ok":false}`)
						return
					}
					want := "fresh-1"
					if count == 4 {
						want = "fresh-3"
					} else if mode == "first-failure" {
						want = "fresh-2"
					}
					if r.URL.Query().Get("id") != want {
						t.Error("transaction reused another row's extracted state")
					}
					fmt.Fprint(w, `{"ok":true}`)
				}
			}))
			defer server.Close()
			endpoint := netip.MustParseAddrPort(strings.TrimPrefix(server.URL, "http://"))
			origin := strings.Replace(server.URL, "127.0.0.1", "serial.example.test", 1)
			python, fixture := serialTestFixture(t, origin, "full-plan")
			command := publishedReceiptCommand()
			command.FormalPlan = nil
			command.Lease.Key.ProjectId = "p1"
			command.DatasetInput.Ref.ProjectId = "p1"
			command.DatasetInput.Ref.DatasetId = "data"
			command.DatasetInput.Ref.Version = 1
			command.DatasetInput.StartRow = 2
			command.DatasetInput.EndRow = 4
			command.SerialPlan = &runnerpb.SerialFormalPlan{PlanSha256: fixture.Digest, PlanJson: fixture.Snapshot}
			rows := []serialInputRow{{2, 2, []byte(`{}`)}, {3, 3, []byte(`{}`)}}
			var failures int64
			var samples []httpSample
			hooks := serialExecutionHooks{
				lookup: func(context.Context, string, string) ([]netip.Addr, error) { return []netip.Addr{endpoint.Addr()}, nil },
				authorize: func(_ context.Context, step *runnerpb.SerialStepIdentity) error {
					if !validSerialExecutionIdentity(step) || step.GetPlanSha256() != fixture.Digest || step.GetStepSha256() != fixture.Steps[step.GetStepNumber()-1] || step.GetRevision() != int64(confirmed.Load()) {
						t.Error("authorization lost exact identity")
					}
					if mode == "revoked" && confirmed.Load() == 1 {
						return errors.New("private-control-error")
					}
					return nil
				},
				observe: func(sample httpSample) error {
					samples = append(samples, sample)
					if mode == "sample-failure" {
						return ErrInvalid
					}
					return nil
				},
				confirm: func(_ context.Context, step *runnerpb.SerialStepIdentity, success bool) (*runnerpb.SerialProgress, error) {
					if int(step.GetRevision()) != len(samples)-1 {
						t.Error("confirmation overtook sample")
					}
					confirmed.Add(1)
					if mode == "lost-ack" {
						return nil, errors.New("private-control-error")
					}
					row, number := step.GetRowIndex(), step.GetStepNumber()+1
					if !success || step.GetStepNumber() == 2 {
						row++
						number = 1
					}
					if !success {
						failures++
					}
					progress := &runnerpb.SerialProgress{RowIndex: row, StepNumber: number, Revision: step.GetRevision() + 1, FailedTransactions: failures, Complete: row == 4}
					switch mode {
					case "wrong-row":
						progress.RowIndex++
					case "wrong-step":
						progress.StepNumber = 1
					case "wrong-revision":
						progress.Revision++
					case "premature-complete":
						progress.Complete = true
					case "wrong-failures":
						progress.FailedTransactions++
					}
					return progress, nil
				},
			}
			ctx, cancel := context.WithTimeout(context.Background(), 8*time.Second)
			defer cancel()
			result, err := executeSerialRows(ctx, command, python, rows, map[string][]netip.AddrPort{origin: {endpoint}}, hooks)
			completed := mode == "success" || mode == "first-failure" || mode == "last-failure"
			if completed {
				wantTraffic := int32(4)
				wantFailed := int64(0)
				if mode != "success" {
					wantFailed = 1
				}
				if mode == "first-failure" {
					wantTraffic = 3
				}
				if err != nil || result.Transactions != 2 || result.FailedTransactions != wantFailed || traffic.Load() != wantTraffic || confirmed.Load() != wantTraffic {
					t.Fatalf("untrusted result %+v traffic=%d confirm=%d err=%v", result, traffic.Load(), confirmed.Load(), err)
				}
			} else if err == nil || strings.Contains(err.Error(), "private-") || traffic.Load() != 1 || result.Transactions != 0 {
				t.Fatalf("continued after uncertainty: %+v traffic=%d err=%v", result, traffic.Load(), err)
			}
			if mode == "sample-failure" && confirmed.Load() != 0 {
				t.Fatal("confirmed without durable observation")
			}
			if mode == "revoked" && confirmed.Load() != 1 {
				t.Fatal("confirmed revoked step as row failure")
			}
			for _, sample := range samples {
				if !validSample(&sample) {
					t.Fatal("invalid numeric observation")
				}
			}
		})
	}
}

func TestSerialRowsScopeSecretsAndResponseBearerToCurrentStep(t *testing.T) {
	for _, mode := range []string{"bearer", "secret", "secret-revoked"} {
		t.Run(mode, func(t *testing.T) {
			var traffic, confirmed, resolved atomic.Int32
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				n := traffic.Add(1)
				if mode != "bearer" && r.Header.Get("Authorization") != fmt.Sprintf("secret-%d", n-1) {
					t.Error("Secret was not resolved for current revision")
				}
				if r.URL.Path == "/login" {
					fmt.Fprintf(w, `{"token":"row-token-%d"}`, n)
					return
				}
				if mode == "bearer" && r.Header.Get("Authorization") != fmt.Sprintf("Bearer row-token-%d", n-1) {
					t.Error("Bearer was not extracted from this row's actual response")
				}
				fmt.Fprint(w, `{"ok":true}`)
			}))
			defer server.Close()
			endpoint := netip.MustParseAddrPort(strings.TrimPrefix(server.URL, "http://"))
			origin := strings.Replace(server.URL, "127.0.0.1", "serial.example.test", 1)
			fixtureMode := "serial-secret"
			if mode == "bearer" {
				fixtureMode = "bearer"
			}
			python, fixture := serialTestFixture(t, origin, fixtureMode)
			command := publishedReceiptCommand()
			command.FormalPlan = nil
			command.Lease.Key.ProjectId = "p1"
			command.DatasetInput.Ref.ProjectId = "p1"
			command.DatasetInput.Ref.DatasetId = "data"
			command.DatasetInput.Ref.Version = 1
			command.DatasetInput.EndRow = 2
			command.SerialPlan = &runnerpb.SerialFormalPlan{PlanSha256: fixture.Digest, PlanJson: fixture.Snapshot}
			hooks := serialExecutionHooks{
				lookup: func(context.Context, string, string) ([]netip.Addr, error) { return []netip.Addr{endpoint.Addr()}, nil },
				authorize: func(_ context.Context, step *runnerpb.SerialStepIdentity) error {
					if step.GetRevision() != int64(confirmed.Load()) {
						t.Error("permission had stale revision")
					}
					return nil
				},
				secrets: func(_ context.Context, step *runnerpb.SerialStepIdentity, refs []runtimeSecretReference) ([]runtimeSecretValue, error) {
					resolved.Add(1)
					if step.GetRowIndex() != int64(confirmed.Load()/2) || step.GetRevision() != int64(confirmed.Load()) || step.GetStepNumber() != confirmed.Load()%2+1 || len(refs) != 1 || refs[0] != (runtimeSecretReference{"key", 1}) {
						t.Error("Secret identity was not exact current position")
					}
					if mode == "secret-revoked" && confirmed.Load() == 1 {
						return nil, ErrInvalid
					}
					return []runtimeSecretValue{{refs[0], fmt.Sprintf("secret-%d", step.GetRevision())}}, nil
				},
				observe: func(sample httpSample) error {
					if !validSample(&sample) {
						t.Error("invalid numeric sample")
					}
					return nil
				},
				confirm: func(_ context.Context, step *runnerpb.SerialStepIdentity, succeeded bool) (*runnerpb.SerialProgress, error) {
					if !succeeded {
						t.Error("control failure submitted as transaction failure")
					}
					count := confirmed.Add(1)
					return &runnerpb.SerialProgress{RowIndex: int64(count / 2), StepNumber: count%2 + 1, Revision: int64(count), Complete: count == 4}, nil
				},
			}
			rows := []serialInputRow{{0, 0, []byte(`{}`)}, {1, 1, []byte(`{}`)}}
			ctx, cancel := context.WithTimeout(context.Background(), 8*time.Second)
			defer cancel()
			result, err := executeSerialRows(ctx, command, python, rows, map[string][]netip.AddrPort{origin: {endpoint}}, hooks)
			if mode == "secret-revoked" {
				if err == nil || traffic.Load() != 1 || confirmed.Load() != 1 || result.Transactions != 0 {
					t.Fatalf("revoked request progressed %+v %v", result, err)
				}
			} else if err != nil || traffic.Load() != 4 || confirmed.Load() != 4 || result.Transactions != 2 {
				t.Fatalf("transaction chain incomplete %+v %v", result, err)
			}
			wantResolved := int32(4)
			if mode == "bearer" {
				wantResolved = 0
			} else if mode == "secret-revoked" {
				wantResolved = 2
			}
			if resolved.Load() != wantResolved {
				t.Fatalf("Secret resolutions=%d want=%d", resolved.Load(), wantResolved)
			}
			for _, row := range rows {
				for _, b := range row.Data {
					if b != 0 {
						t.Fatal("private row data retained after command ended")
					}
				}
			}
		})
	}
}
