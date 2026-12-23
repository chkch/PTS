package nativeexecutor

import (
	"context"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"net/netip"
	"strings"
	"testing"
	"time"
)

func TestObserveHTTPReadsBodyAndReportsActualSend(t *testing.T) {
	for _, mode := range []string{"success", "denied", "server_error", "timeout", "oversized"} {
		t.Run(mode, func(t *testing.T) {
			received := make(chan struct{}, 1)
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				received <- struct{}{}
				switch mode {
				case "timeout":
					w.Header().Set("Content-Length", "3")
					w.WriteHeader(200)
					w.(http.Flusher).Flush()
					<-r.Context().Done()
				case "oversized":
					fmt.Fprint(w, strings.Repeat("x", maxResponseBytes+1))
				case "server_error":
					w.WriteHeader(500)
					fmt.Fprint(w, "bad")
				default:
					w.Header().Set("Content-Length", "3")
					w.WriteHeader(200)
					w.(http.Flusher).Flush()
					time.Sleep(30 * time.Millisecond)
					fmt.Fprint(w, "yes")
				}
			}))
			defer server.Close()
			endpoint, err := netip.ParseAddrPort(strings.TrimPrefix(server.URL, "http://"))
			if err != nil {
				t.Fatal(err)
			}
			target, err := NewTargetClient(server.URL, []netip.AddrPort{endpoint}, func(context.Context) error {
				if mode == "denied" {
					return errors.New("private-rejection")
				}
				return nil
			})
			if err != nil {
				t.Fatal(err)
			}
			request, _ := http.NewRequest(http.MethodGet, server.URL+"/private-body", nil)
			timeout := time.Second
			if mode == "timeout" {
				timeout = 40 * time.Millisecond
			}
			sample := observeRequest(context.Background(), PreparedPlanRow{Index: 7, request: request, connectTimeout: timeout, requestTimeout: timeout}, target)
			if !validSample(&sample) {
				t.Fatalf("invalid sample: %+v", sample)
			}
			if sample.Index != 7 || sample.DurationUS < 0 {
				t.Fatal("sample identity/time missing")
			}
			if mode == "denied" {
				if sample.Sent || sample.Status != "failed" {
					t.Fatalf("denial claimed send: %+v", sample)
				}
				select {
				case <-received:
					t.Fatal("denied request reached target")
				default:
				}
				return
			}
			if !sample.Sent {
				t.Fatal("written request was not counted")
			}
			switch mode {
			case "success":
				if sample.Status != "success" || sample.DurationUS < 25_000 || sample.BytesReceived != 3 {
					t.Fatalf("body completion missing: %+v", sample)
				}
			case "timeout":
				if sample.Status != "timeout" {
					t.Fatalf("read timeout lost: %+v", sample)
				}
			case "oversized":
				if sample.Status != "failed" || sample.BytesReceived != maxResponseBytes+1 {
					t.Fatalf("body bound lost: %+v", sample)
				}
			case "server_error":
				if sample.Status != "failed" || sample.BytesReceived != 3 {
					t.Fatalf("HTTP failure lost: %+v", sample)
				}
			}
		})
	}
}
