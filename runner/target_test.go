package nativeexecutor

import (
	"context"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"net/netip"
	"strconv"
	"strings"
	"sync/atomic"
	"testing"
)

func TestTargetClientRechecksDNSAndAuthorizationBeforeDial(t *testing.T) {
	var hits atomic.Int32
	var host atomic.Value
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		hits.Add(1)
		host.Store(r.Host)
		if r.URL.Path == "/redirect" {
			http.Redirect(w, r, "/next", http.StatusTemporaryRedirect)
		}
	}))
	defer server.Close()
	endpoint := netip.MustParseAddrPort(strings.TrimPrefix(server.URL, "http://"))
	origin := "http://test.invalid:" + strconv.Itoa(int(endpoint.Port()))
	var denied bool
	checks := 0
	client, err := NewTargetClient(origin, []netip.AddrPort{endpoint}, func(context.Context) error {
		checks++
		if denied {
			return errors.New("revoked")
		}
		return nil
	})
	if err != nil {
		t.Fatal(err)
	}
	answers := []netip.Addr{endpoint.Addr()}
	client.lookup = func(_ context.Context, network, hostname string) ([]netip.Addr, error) {
		if network != "ip" || hostname != "test.invalid" {
			t.Fatalf("unexpected lookup %s %s", network, hostname)
		}
		return answers, nil
	}
	do := func(target, override string) error {
		t.Helper()
		req, err := http.NewRequest(http.MethodGet, target, nil)
		if err != nil {
			t.Fatal(err)
		}
		if override != "" {
			req.Host = override
		}
		resp, err := client.Do(req)
		if resp != nil {
			io.Copy(io.Discard, resp.Body)
			resp.Body.Close()
		}
		return err
	}

	t.Setenv("HTTP_PROXY", "http://127.0.0.1:1")
	if err := do(origin+"/ok", ""); err != nil || hits.Load() != 1 {
		t.Fatalf("approved request: hits=%d err=%v", hits.Load(), err)
	}
	if got := host.Load(); got != strings.TrimPrefix(origin, "http://") {
		t.Fatalf("HTTP host changed to %v", got)
	}

	for _, test := range []struct{ url, host string }{
		{server.URL, ""},
		{origin, "other.invalid"},
		{"http://test.invalid:1", ""},
		{strings.Replace(origin, "http:", "https:", 1), ""},
		{strings.Replace(origin, "://", "://user@", 1), ""},
	} {
		if err := do(test.url, test.host); err == nil {
			t.Errorf("unexpected approval: %+v", test)
		}
	}
	answers = []netip.Addr{endpoint.Addr(), netip.MustParseAddr("127.0.0.2")}
	if err := do(origin, ""); err == nil {
		t.Fatal("mixed DNS answer was accepted")
	}
	answers = nil
	if err := do(origin, ""); err == nil {
		t.Fatal("empty DNS answer was accepted")
	}
	answers = []netip.Addr{endpoint.Addr()}
	denied = true
	if err := do(origin, ""); err == nil {
		t.Fatal("revoked approval was accepted")
	}
	if hits.Load() != 1 || checks != 2 {
		t.Fatalf("refused requests: hits=%d checks=%d", hits.Load(), checks)
	}
	denied = false
	if err := do(origin+"/redirect", ""); err == nil || hits.Load() != 2 {
		t.Fatalf("redirect: hits=%d err=%v", hits.Load(), err)
	}
}

func TestTargetClientValidatesLiteralPortAndTLS(t *testing.T) {
	server := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		t.Error("sent request with an untrusted certificate")
	}))
	defer server.Close()
	endpoint := netip.MustParseAddrPort(strings.TrimPrefix(server.URL, "https://"))
	authorize := func(context.Context) error { return nil }
	wrongPort := netip.AddrPortFrom(endpoint.Addr(), 1)
	if _, err := NewTargetClient(server.URL, []netip.AddrPort{wrongPort}, authorize); err == nil {
		t.Fatal("invalid port policy accepted")
	}
	client, err := NewTargetClient(server.URL, []netip.AddrPort{endpoint}, authorize)
	if err != nil {
		t.Fatal(err)
	}
	client.lookup = func(context.Context, string, string) ([]netip.Addr, error) {
		t.Fatal("literal IP was passed to DNS")
		return nil, nil
	}
	req, err := http.NewRequest(http.MethodGet, server.URL, nil)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := client.Do(req); err == nil || !strings.Contains(err.Error(), "certificate") {
		t.Fatalf("expected certificate rejection, got %v", err)
	}
}
