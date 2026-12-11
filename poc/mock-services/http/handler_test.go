package mockhttp

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

func call(h http.Handler, method, path, body string) *httptest.ResponseRecorder {
	w := httptest.NewRecorder()
	h.ServeHTTP(w, httptest.NewRequest(method, path, strings.NewReader(body)))
	return w
}

func TestEchoAndStats(t *testing.T) {
	h := NewHandler()
	for _, method := range []string{"GET", "POST"} {
		if w := call(h, method, "/v1/echo?namespace=alpha", `{"n":3}`); w.Code != 200 {
			t.Fatalf("echo status %d", w.Code)
		}
	}
	if w := call(h, "GET", "/v1/fail?namespace=alpha", ""); w.Code != 500 {
		t.Fatalf("failure status %d", w.Code)
	}
	for i := 0; i < 2; i++ {
		w := call(h, "GET", "/__admin/stats?namespace=alpha", "")
		var stats map[string]int
		if err := json.Unmarshal(w.Body.Bytes(), &stats); err != nil {
			t.Fatal(err)
		}
		if stats["received"] != 3 || stats["completed"] != 3 || stats["failed"] != 1 {
			t.Fatalf("wrong truth %v", stats)
		}
	}
	w := call(h, "GET", "/__admin/stats?namespace=other", "")
	var stats map[string]int
	json.Unmarshal(w.Body.Bytes(), &stats)
	if stats["received"] != 0 {
		t.Fatal("namespace leak")
	}
}

func TestBoundedAndInvalidRequests(t *testing.T) {
	h := NewHandler()
	cases := []struct {
		method, path, body string
		code               int
	}{
		{"GET", "/v1/echo", "", 400},
		{"GET", "/v1/echo?namespace=invalid!", "", 400},
		{"POST", "/v1/echo?namespace=a", strings.Repeat("x", 4097), 413},
		{"PUT", "/v1/echo?namespace=a", "", 405},
		{"GET", "/v1/slow?namespace=a&delay_ms=99999", "", 400},
	}
	for _, c := range cases {
		if w := call(h, c.method, c.path, c.body); w.Code != c.code {
			t.Errorf("%s: %d expected %d", c.path, w.Code, c.code)
		}
	}
}

func TestSlowHonorsCancellation(t *testing.T) {
	h := NewHandler()
	ctx, cancel := context.WithCancel(context.Background())
	req := httptest.NewRequest("GET", "/v1/slow?namespace=a&delay_ms=2000", nil).WithContext(ctx)
	done := make(chan struct{})
	go func() { h.ServeHTTP(httptest.NewRecorder(), req); close(done) }()
	time.Sleep(20 * time.Millisecond)
	cancel()
	select {
	case <-done:
	case <-time.After(300 * time.Millisecond):
		t.Fatal("request cancellation not honored")
	}
}

func TestVerifyMatchesRequestContentWithoutEcho(t *testing.T) {
	h := NewHandler()
	req := httptest.NewRequest("POST", "/v1/verify/first?namespace=verify&account=private-row", strings.NewReader(`{"account":"private-row"}`))
	req.Header.Set("Authorization", "Bearer private-token")
	req.Header.Set("Content-Type", "application/json")
	digest := requestDigest(req.Method, req.URL.RequestURI(), req.Header,
		[]byte(`{"account":"private-row"}`))
	registered := call(h, "POST", "/__admin/expect?namespace=verify", fmt.Sprintf(`{"digests":["%s"]}`, digest))
	if registered.Code != 200 {
		t.Fatalf("register %d", registered.Code)
	}
	w := httptest.NewRecorder()
	h.ServeHTTP(w, req)
	if w.Code != 200 || strings.Contains(w.Body.String(), "private") {
		t.Fatalf("wire mismatch or data echo: %d %s", w.Code, w.Body.String())
	}
	stats := call(h, "GET", "/__admin/verification?namespace=verify", "")
	if !strings.Contains(stats.Body.String(), `"matched":1`) {
		t.Fatal(stats.Body.String())
	}
	w = call(h, "POST", "/v1/verify/second?namespace=verify", "wrong")
	if w.Code != 400 {
		t.Fatalf("unexpected verify status %d", w.Code)
	}
}

func TestVerifyRejectsInvalidFixtureSignatureEvenWhenDigestMatches(t *testing.T) {
	h := NewHandler()
	req := httptest.NewRequest("POST", "/v1/verify?namespace=signed", strings.NewReader(`{"n":1}`))
	req.Header.Set("Authorization", "Bearer private")
	req.Header.Set("X-Fixture-Signature", "incorrect")
	digest := requestDigest(req.Method, req.URL.RequestURI(), req.Header, []byte(`{"n":1}`))
	if w := call(h, "POST", "/__admin/expect?namespace=signed", fmt.Sprintf(`{"digests":["%s"]}`, digest)); w.Code != 200 {
		t.Fatal(w.Code)
	}
	w := httptest.NewRecorder()
	h.ServeHTTP(w, req)
	if w.Code != 400 || strings.Contains(w.Body.String(), "private") {
		t.Fatal(w.Code, w.Body.String())
	}
}
