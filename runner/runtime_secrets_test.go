package nativeexecutor

import (
	"context"
	"fmt"
	"net/http"
	"net/http/httptest"
	"net/netip"
	"strings"
	"testing"
	"time"
)

func TestRuntimeSecretsResolveFreshAndNeverChangePreparedRequest(t *testing.T) {
	seen := make(chan string, 2)
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		seen <- r.Header.Get("X-API-Key")
		w.WriteHeader(204)
	}))
	defer server.Close()
	endpoint := netip.MustParseAddrPort(strings.TrimPrefix(server.URL, "http://"))
	target, err := NewTargetClient(server.URL, []netip.AddrPort{endpoint}, func(context.Context) error { return nil })
	if err != nil {
		t.Fatal(err)
	}
	ref := runtimeSecretReference{"key", 1}
	calls := 0
	target.resolveSecrets = func(_ context.Context, refs []runtimeSecretReference) ([]runtimeSecretValue, error) {
		calls++
		if len(refs) != 1 || refs[0] != ref {
			return nil, ErrInvalid
		}
		return []runtimeSecretValue{{ref, fmt.Sprintf("runtime-value-%d", calls)}}, nil
	}
	request, _ := http.NewRequest(http.MethodGet, server.URL, nil)
	request.Header.Set("X-API-Key", deferredSecret)
	row := PreparedPlanRow{request: request, requestTimeout: time.Second, connectTimeout: time.Second,
		secretHeaders: []runtimeSecretHeader{{"x-api-key", ref, ""}}}
	for i := 1; i <= 2; i++ {
		response, err := row.Do(context.Background(), target)
		if err != nil {
			t.Fatal(err)
		}
		response.Body.Close()
		if value := <-seen; value != fmt.Sprintf("runtime-value-%d", i) {
			t.Fatal("secret was cached between requests")
		}
	}
	if request.Header.Get("X-API-Key") != deferredSecret {
		t.Fatal("transient value mutated prepared metadata")
	}
}

func TestRuntimeSecretResponseMismatchAndInjectionFailBeforeSending(t *testing.T) {
	ref := runtimeSecretReference{"key", 1}
	for _, mode := range []string{"missing", "duplicate", "foreign", "empty", "newline", "oversized"} {
		t.Run(mode, func(t *testing.T) {
			values := []runtimeSecretValue{{ref, "synthetic-value"}}
			switch mode {
			case "missing":
				values = nil
			case "duplicate":
				values = append(values, values[0])
			case "foreign":
				values[0].Ref.Version = 2
			case "empty":
				values[0].Value = ""
			case "newline":
				values[0].Value = "private\r\ninjection"
			case "oversized":
				values[0].Value = strings.Repeat("x", 8193)
			}
			if _, err := resolvedValues([]runtimeSecretReference{ref}, values); err != ErrInvalid {
				t.Fatal("invalid secret response accepted")
			}
		})
	}
}
