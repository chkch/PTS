package nativeexecutor

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"net/netip"
	"os"
	"os/exec"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

const serialFixtureScript = `
import json,sys
from pathlib import Path
from pts_platform.http_spec.assets import HttpDraftVersionStore
from pts_platform.http_spec.draft import HttpRequestDraft
from pts_platform.http_spec.models import checksum
from pts_platform.http_spec.scenarios import HttpScenarioDraftVersionStore,SerialHttpScenarioDraft
from pts_platform.version_storage import SQLiteVersionRows,VersionTable
from pts_platform.leases.plan import SerialDatasetExecutionPlan
path=Path(sys.argv[1])/"versions.sqlite"
origin,mode=sys.argv[2:]
assets=HttpDraftVersionStore(SQLiteVersionRows(path,VersionTable.HTTP_DRAFT),SQLiteVersionRows(path,VersionTable.HTTP_PUBLICATION))
refs=[]
for name,query in (("login",[]),("orders",[{"name":"id","value":"fixed"}])):
 if mode=="data" and name=="login":query=[{"name":"account","value":"fixed"}]
 config={"base_url":origin}
 if mode in ("secret","serial-secret"):config["headers"]=[{"name":"Authorization","value":{"secret_id":"key","version":1}}]
 draft=HttpRequestDraft.model_validate({"spec":{"project_id":"p1","request_id":name,"path":"/"+name,"query":query},"config":config})
 saved=assets.save("p1",name,1,draft)
 refs.append(assets.publish("p1",name,1,saved.content_sha256).model_dump(mode="json"))
steps=[{**refs[0],"extract":{"token":"$.token"}},
       {**refs[1],"variables":{"id":"${txn.token}"},"query_bindings":{"id":"id"},"body_assertion":{"path":"$.ok","equals":True}}]
if mode=="expected404":steps[0]["expected_status"]=404
if mode=="data":steps[0].update({"data_variables":{"account":"account"},"query_bindings":{"account":"account"}})
if mode=="bearer":steps[1].update({"variables":{"auth":"${txn.token}"},"query_bindings":{},"runtime_bearer_parameter":"auth"})
store=HttpScenarioDraftVersionStore(SQLiteVersionRows(path,VersionTable.HTTP_SCENARIO_DRAFT),assets)
saved=store.save("p1","chain",1,SerialHttpScenarioDraft.model_validate({"mode":"serial","steps":steps}))
snapshot=store.snapshot("p1","chain",1,saved.content_sha256)
execution=snapshot
if mode in ("full-plan","data","bearer","serial-secret"):execution=SerialDatasetExecutionPlan(snapshot=snapshot,dataset={"dataset_ref":{"project_id":"p1","dataset_id":"data","version":1,"content_sha256":"a"*64,"schema_sha256":"b"*64}})
private_input=execution.model_dump(mode="json")
if mode=="data":private_input={"plan":private_input,"data":{"account":"private-row/a b","unused":"unmapped-private-row"}}
print(json.dumps({"snapshot":private_input,"digest":checksum(execution.model_dump(mode="json")),"steps":[checksum(step.model_dump(mode="json")) for step in snapshot.payload.steps]}))
`

type serialFixture struct {
	Snapshot json.RawMessage `json:"snapshot"`
	Digest   string          `json:"digest"`
	Steps    []string        `json:"steps"`
}

func serialTestFixture(t *testing.T, origin, mode string) (string, serialFixture) {
	t.Helper()
	python := os.Getenv("PTS_TEST_RECEIPT_PYTHON")
	if python == "" {
		t.Skip("set PTS_TEST_RECEIPT_PYTHON to the installed platform Python")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	command := exec.CommandContext(ctx, python, "-I", "-c", serialFixtureScript, t.TempDir(), origin, mode)
	output, err := command.Output()
	if err != nil {
		t.Fatal("serial fixture creation failed", err)
	}
	var fixture serialFixture
	if json.Unmarshal(output, &fixture) != nil {
		t.Fatal("invalid serial fixture")
	}
	return python, fixture
}

func TestSerialRuntimeRealResponsesAndFailures(t *testing.T) {
	for _, mode := range []string{"success", "last-failure", "invalid-json", "oversized", "revoked", "timeout", "secret", "expected404", "unapproved-dns", "full-plan", "data", "bearer"} {
		t.Run(mode, func(t *testing.T) {
			var traffic, authorized, resolved atomic.Int32
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				count := traffic.Add(1)
				if mode == "data" && r.URL.Path == "/login" && r.URL.Query().Get("account") != "private-row/a b" {
					t.Error("actual request lost pinned row parameter binding")
				}
				if mode == "secret" && r.Header.Get("Authorization") != fmt.Sprintf("runtime-value-%d", count) {
					t.Error("wrong per-request runtime secret")
				}
				if r.URL.Path == "/login" {
					switch mode {
					case "timeout":
						w.Header().Set("Content-Length", "99")
						w.WriteHeader(200)
						w.(http.Flusher).Flush()
						<-r.Context().Done()
						return
					case "oversized":
						fmt.Fprint(w, strings.Repeat("x", maxResponseBytes+1))
						return
					case "invalid-json":
						fmt.Fprint(w, "private-invalid-marker")
						return
					case "expected404":
						w.WriteHeader(404)
					}
					if mode == "bearer" {
						fmt.Fprint(w, `{"token":"private.runtime.token","ignored":"private-unmapped-marker"}`)
					} else {
						fmt.Fprint(w, `{"token":"private-runtime-text/a b","ignored":"private-unmapped-marker"}`)
					}
				} else {
					if mode == "bearer" {
						if r.Header.Get("Authorization") != "Bearer private.runtime.token" || r.URL.Query().Get("id") != "fixed" {
							t.Error("real response token was not confined to Authorization")
						}
					} else if r.URL.Query().Get("id") != "private-runtime-text/a b" {
						t.Error("response variable missing from actual next request")
					}
					fmt.Fprintf(w, `{"ok":%t}`, mode != "last-failure")
				}
			}))
			defer server.Close()
			endpoint := netip.MustParseAddrPort(strings.TrimPrefix(server.URL, "http://"))
			origin := strings.Replace(server.URL, "127.0.0.1", "serial.example.test", 1)
			python, fixture := serialTestFixture(t, origin, mode)
			ctx, cancel := context.WithTimeout(context.Background(), 8*time.Second)
			defer cancel()
			session, err := newSerialSession(ctx, python, fixture.Snapshot, fixture.Digest)
			if err != nil {
				t.Fatal(err)
			}
			defer session.close()
			successful := mode == "bearer" || mode == "data" || mode == "full-plan" || mode == "success" || mode == "secret" || mode == "expected404"
			for number := int32(1); number <= 2; number++ {
				request, err := session.next()
				if err != nil || request == nil {
					t.Fatal("prepare failed", err)
				}
				if request.identity.GetPlanSha256() != fixture.Digest || request.identity.GetStepNumber() != number || request.identity.GetStepSha256() != fixture.Steps[number-1] {
					t.Fatal("step identity changed")
				}
				target, err := NewTargetClient(origin, []netip.AddrPort{endpoint}, func(context.Context) error {
					authorized.Add(1)
					if mode == "revoked" && number == 2 {
						return errors.New("private-denial-marker")
					}
					return nil
				})
				if err != nil {
					t.Fatal(err)
				}
				target.lookup = func(context.Context, string, string) ([]netip.Addr, error) {
					if mode == "unapproved-dns" {
						return []netip.Addr{netip.MustParseAddr("127.0.0.2")}, nil
					}
					return []netip.Addr{endpoint.Addr()}, nil
				}
				target.resolveSecrets = func(_ context.Context, refs []runtimeSecretReference) ([]runtimeSecretValue, error) {
					count := resolved.Add(1)
					if len(refs) != 1 || refs[0] != (runtimeSecretReference{"key", 1}) {
						return nil, ErrInvalid
					}
					return []runtimeSecretValue{{refs[0], fmt.Sprintf("runtime-value-%d", count)}}, nil
				}
				if mode == "timeout" {
					// Narrow only this transport test deadline; public drafts keep their fixed defaults.
					request.row.requestTimeout = 80 * time.Millisecond
				}
				sample, err := request.execute(target)
				if !validSample(&sample) {
					t.Fatal("invalid numeric serial observation", sample)
				}
				expectedFailure := mode == "unapproved-dns" || mode == "invalid-json" || mode == "oversized" || mode == "timeout" || (number == 2 && !successful)
				if expectedFailure {
					if err == nil || sample.Status == "success" {
						t.Fatal("failed transaction reported success")
					}
					if (mode == "revoked" || mode == "unapproved-dns") && sample.Sent {
						t.Fatal("revoked request sent")
					}
					if mode == "timeout" && sample.Status != "timeout" {
						t.Fatal("timeout misclassified")
					}
					if !session.closed || session.process.ProcessState == nil {
						t.Fatal("failed runtime process not reaped")
					}
					break
				}
				if err != nil || sample.Status != "success" {
					t.Fatal("real request failed", err)
				}
				if mode == "secret" && request.row.request.Header.Get("Authorization") != deferredSecret {
					t.Fatal("secret persisted into prepared request")
				}
				if strings.Contains(fmt.Sprintf("%+v %#v", request, request), "private-runtime") {
					t.Fatal("request String leaked bound values")
				}
			}
			if successful {
				final, err := session.next()
				if err != nil || final != nil {
					t.Fatal("transaction not complete", err)
				}
				if traffic.Load() != 2 || authorized.Load() != 2 {
					t.Fatal("missing real traffic or connection checks")
				}
				if mode == "secret" && resolved.Load() != 2 {
					t.Fatal("secret resolver cached between requests")
				}
			} else {
				expected := int32(1)
				if mode == "unapproved-dns" {
					expected = 0
				}
				if mode == "last-failure" {
					expected = 2
				}
				if traffic.Load() != expected {
					t.Fatal("unexpected traffic after failure", traffic.Load())
				}
			}
		})
	}
}

func TestSerialRuntimeRequiresLeaseAndReapsAfterCancellation(t *testing.T) {
	python, fixture := serialTestFixture(t, "http://serial.example.test", "success")
	if _, err := newSerialSession(context.Background(), python, fixture.Snapshot, fixture.Digest); !errors.Is(err, ErrInvalid) {
		t.Fatal("unbounded session accepted")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	session, err := newSerialSession(ctx, python, fixture.Snapshot, fixture.Digest)
	if err != nil {
		t.Fatal(err)
	}
	start := time.Now()
	cancel()
	if _, err = session.next(); err == nil {
		t.Fatal("canceled session prepared a request")
	}
	if session.process.ProcessState == nil || time.Since(start) > 1500*time.Millisecond {
		t.Fatal("canceled child not reaped promptly")
	}
}

func TestSerialRuntimeRejectsForeignPlanBeforeAnyRequest(t *testing.T) {
	python, fixture := serialTestFixture(t, "http://serial.example.test", "success")
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	session, err := newSerialSession(ctx, python, fixture.Snapshot, strings.Repeat("0", 64))
	if err != nil {
		t.Fatal(err)
	}
	defer session.close()
	if _, err := session.next(); err == nil || !session.closed {
		t.Fatal("foreign full plan digest accepted")
	}
}

func TestSerialRuntimeRejectsStepReplayWithoutTraffic(t *testing.T) {
	var traffic atomic.Int32
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		traffic.Add(1)
		fmt.Fprint(w, `{"token":"private-runtime-text"}`)
	}))
	defer server.Close()
	endpoint := netip.MustParseAddrPort(strings.TrimPrefix(server.URL, "http://"))
	origin := strings.Replace(server.URL, "127.0.0.1", "serial.example.test", 1)
	python, fixture := serialTestFixture(t, origin, "success")
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	session, err := newSerialSession(ctx, python, fixture.Snapshot, fixture.Digest)
	if err != nil {
		t.Fatal(err)
	}
	defer session.close()
	request, err := session.next()
	if err != nil {
		t.Fatal(err)
	}
	target, err := NewTargetClient(origin, []netip.AddrPort{endpoint}, func(context.Context) error { return nil })
	if err != nil {
		t.Fatal(err)
	}
	target.lookup = func(context.Context, string, string) ([]netip.Addr, error) { return []netip.Addr{endpoint.Addr()}, nil }
	if _, err = request.execute(target); err != nil {
		t.Fatal(err)
	}
	if _, err = request.execute(target); err == nil || traffic.Load() != 1 || !session.closed {
		t.Fatal("old step replay sent traffic")
	}
}
