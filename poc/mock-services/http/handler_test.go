package mockhttp

import (
	"context"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"fmt"
	"math"
	"net/http"
	"net/http/httptest"
	"reflect"
	"slices"
	"strings"
	"testing"
	"time"
)

func sum(values []int) int {
	total := 0
	for _, value := range values {
		total += value
	}
	return total
}

func call(h http.Handler, method, path, body string) *httptest.ResponseRecorder {
	w := httptest.NewRecorder()
	h.ServeHTTP(w, httptest.NewRequest(method, path, strings.NewReader(body)))
	return w
}

func configure(t *testing.T, h http.Handler, namespace, faults string) int {
	t.Helper()
	w := call(h, "POST", "/__admin/config?namespace="+namespace, faults)
	if w.Code != 200 && w.Code != 409 {
		t.Fatalf("configure %s: %d %s", namespace, w.Code, w.Body.String())
	}
	return w.Code
}

func stats(t *testing.T, h http.Handler, namespace string) Counts {
	t.Helper()
	w := call(h, "GET", "/__admin/stats?namespace="+namespace, "")
	var counts Counts
	if err := json.Unmarshal(w.Body.Bytes(), &counts); err != nil {
		t.Fatal(err)
	}
	if counts.Statuses == nil {
		t.Fatalf("statuses missing from %s", w.Body.String())
	}
	return counts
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
		counts := stats(t, h, "alpha")
		if counts.Received != 3 || counts.Completed != 3 || counts.Failed != 1 {
			t.Fatalf("wrong truth %+v", counts)
		}
		if counts.Statuses["200"] != 2 || counts.Statuses["500"] != 1 || len(counts.Statuses) != 2 {
			t.Fatalf("wrong statuses %+v", counts.Statuses)
		}
	}
	if counts := stats(t, h, "other"); counts.Received != 0 {
		t.Fatal("namespace leak")
	}
}

func TestConfigFreezesFaultsBeforeTheFirstRequest(t *testing.T) {
	h := NewHandler()
	for _, invalid := range []string{
		`{"drop_every":1}`, `{"error_every":-1}`, `{"error_every":2,"error_status":302}`,
		`{"delay_ms":2001}`, `{"limit_per_second":1.5}`, `not json`,
	} {
		if w := call(h, "POST", "/__admin/config?namespace=locked", invalid); w.Code != 400 {
			t.Errorf("%s accepted: %d", invalid, w.Code)
		}
	}
	if w := call(h, "POST", "/__admin/config?namespace=locked", `{"error_every":2}`); w.Code != 200 {
		t.Fatal(w.Code)
	}
	call(h, "GET", "/v1/echo?namespace=locked", "")
	if w := call(h, "POST", "/__admin/config?namespace=locked", `{}`); w.Code != 409 {
		t.Fatalf("reconfigure after a request: %d", w.Code)
	}
	if w := call(h, "GET", "/v1/echo?namespace=free", ""); w.Code != 200 {
		t.Fatal("faults leaked into another namespace")
	}
}

func TestFaultsAreDeterministicAndCounted(t *testing.T) {
	h := NewHandler()
	configure(t, h, "error", `{"error_every":4,"error_status":503}`)
	for i := 0; i < 8; i++ {
		w := call(h, "GET", "/v1/echo?namespace=error", "")
		want := 200
		if (i+1)%4 == 0 {
			want = 503
		}
		if w.Code != want {
			t.Fatalf("request %d: %d expected %d", i+1, w.Code, want)
		}
	}
	if counts := stats(t, h, "error"); counts.Faults.Error != 2 || counts.Failed != 2 ||
		counts.Statuses["503"] != 2 || counts.Statuses["200"] != 6 {
		t.Fatalf("error truth %+v", counts)
	}
	configure(t, h, "default", `{"error_every":1}`)
	if w := call(h, "GET", "/v1/echo?namespace=unconfigured", ""); w.Code != 200 {
		t.Fatal("unconfigured namespace failed")
	}
	if w := call(h, "GET", "/v1/echo?namespace=default", ""); w.Code != 500 {
		t.Fatalf("default error status %d", w.Code)
	}

	pinned := time.Date(2026, 1, 1, 0, 0, 0, 0, time.UTC)
	now = func() time.Time { return pinned }
	t.Cleanup(func() { now = time.Now })

	configure(t, h, "limited", `{"limit_per_second":2}`)
	codes := []int{}
	for i := 0; i < 3; i++ {
		codes = append(codes, call(h, "GET", "/v1/echo?namespace=limited", "").Code)
	}
	counts := stats(t, h, "limited")
	if strings.Trim(fmt.Sprint(codes), "[]") != "200 200 429" || counts.Faults.RateLimited != 1 ||
		counts.Statuses["429"] != 1 {
		t.Fatalf("rate limit %v %+v", codes, counts)
	}

	// The rate limit outranks the error status: the second request is an error because the
	// allowance still holds, the fourth is a 429 although its sequence number is an error.
	configure(t, h, "both", `{"error_every":2,"limit_per_second":2}`)
	codes = nil
	for i := 0; i < 4; i++ {
		codes = append(codes, call(h, "GET", "/v1/echo?namespace=both", "").Code)
	}
	if counts := stats(t, h, "both"); fmt.Sprint(codes) != "[200 500 429 429]" ||
		counts.Faults.RateLimited != 2 || counts.Faults.Error != 1 {
		t.Fatalf("precedence %v %+v", codes, counts.Faults)
	}
	configure(t, h, "close", `{"close_every":2,"timeout_every":2}`)
	for i := 0; i < 2; i++ {
		call(h, "GET", "/v1/echo?namespace=close", "")
	}
	if counts := stats(t, h, "close"); counts.Faults.Closed != 1 || counts.Faults.Timeout != 0 ||
		counts.Completed != 2 || len(counts.Statuses) != 1 || counts.Statuses["200"] != 1 {
		t.Fatalf("close truth %+v", counts)
	}
}

func TestTimeoutFaultIsNeverAnswered(t *testing.T) {
	h := NewHandler()
	configure(t, h, "slow", `{"timeout_every":2}`)
	if w := call(h, "GET", "/v1/echo?namespace=slow", ""); w.Code != 200 {
		t.Fatal(w.Code)
	}
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	req := httptest.NewRequest("POST", "/v1/echo?namespace=slow", strings.NewReader(`{}`)).WithContext(ctx)
	done := make(chan struct{})
	go func() { h.ServeHTTP(httptest.NewRecorder(), req); close(done) }()
	time.Sleep(20 * time.Millisecond)
	select {
	case <-done:
		t.Fatal("timed-out request was answered")
	default:
	}
	cancel()
	select {
	case <-done:
	case <-time.After(time.Second):
		t.Fatal("client disconnect not honored")
	}
	if counts := stats(t, h, "slow"); counts.Faults.Timeout != 1 || counts.Received != 2 ||
		counts.Completed != 2 || counts.Failed != 0 {
		t.Fatalf("timeout truth %+v", counts)
	}
}

func TestConfiguredDelayAppliesToEveryAnswer(t *testing.T) {
	h := NewHandler()
	configure(t, h, "delayed", `{"delay_ms":120,"error_every":2}`)
	for i := 0; i < 2; i++ {
		start := time.Now()
		call(h, "GET", "/v1/echo?namespace=delayed", "")
		if time.Since(start) < 120*time.Millisecond {
			t.Fatalf("request %d not delayed", i+1)
		}
	}
	if counts := stats(t, h, "delayed"); counts.Statuses["200"] != 1 || counts.Statuses["500"] != 1 {
		t.Fatalf("delayed truth %+v", counts)
	}
}

func TestCloseFaultEndsTheConnectionWithoutAnAnswer(t *testing.T) {
	server := httptest.NewServer(NewHandler())
	defer server.Close()
	client := server.Client()
	response, err := client.Post(server.URL+"/__admin/config?namespace=close", "application/json",
		strings.NewReader(`{"close_every":2}`))
	if err != nil || response.StatusCode != 200 {
		t.Fatalf("configure %v %v", err, response)
	}
	response.Body.Close()
	for i := 0; i < 2; i++ {
		response, err := client.Post(server.URL+"/v1/echo?namespace=close", "application/json",
			strings.NewReader(`{"n":1}`))
		if i == 0 && (err != nil || response.StatusCode != 200) {
			t.Fatalf("first request %v %v", err, response)
		}
		if i == 1 && err == nil {
			response.Body.Close()
			t.Fatalf("closed request got a status %d", response.StatusCode)
		}
		if err == nil {
			response.Body.Close()
		}
	}
	var counts Counts
	response, err = client.Get(server.URL + "/__admin/stats?namespace=close")
	if err != nil {
		t.Fatal(err)
	}
	defer response.Body.Close()
	if err := json.NewDecoder(response.Body).Decode(&counts); err != nil {
		t.Fatal(err)
	}
	if counts.Received != 2 || counts.Completed != 2 || counts.Faults.Closed != 1 ||
		counts.Statuses["200"] != 1 || len(counts.Statuses) != 1 {
		t.Fatalf("close truth %+v", counts)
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
		{"GET", "/__admin/config?namespace=a", "", 404},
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

func TestDistributedDelayIsSeededBoundedAndCounted(t *testing.T) {
	h := NewHandler()
	for _, invalid := range []string{
		`{"delay_dist":"exponential"}`, `{"delay_ms":5,"delay_dist":"uniform"}`,
		`{"delay_ms":5,"delay_dist":"exponential","seed":-1}`,
		`{"delay_ms":5,"delay_dist":"exponential","seed":2147483648}`,
	} {
		if w := call(h, "POST", "/__admin/config?namespace=invalid", invalid); w.Code != 400 {
			t.Errorf("%s accepted: %d", invalid, w.Code)
		}
	}
	if got := delay(Faults{DelayMs: 120}, 7); got != 120 {
		t.Fatalf("a fixed delay varies: %d", got)
	}
	// An exponential delay with mean 200 ms has its median, 90th and 99th percentile at
	// 138.6, 460.5 and 921.0 ms.
	faults := Faults{DelayMs: 200, DelayDist: "exponential", Seed: 1}
	samples := make([]int, 0, 100_000)
	total, other := 0, 0
	for seq := 1; seq <= 100_000; seq++ {
		samples = append(samples, delay(faults, seq))
		total += delay(faults, seq)
		other += delay(Faults{DelayMs: 200, DelayDist: "exponential", Seed: 2}, seq)
	}
	if other == total {
		t.Fatal("the seed does not change the sample sequence")
	}
	slices.Sort(samples)
	quantile := func(p float64) int {
		return samples[int(math.Ceil(p*float64(len(samples))))-1]
	}
	if mean := float64(total) / float64(len(samples)); math.Abs(mean-200) > 4 {
		t.Fatalf("mean %.3f ms", mean)
	}
	for _, want := range []struct{ p, ms float64 }{{0.5, 138.6}, {0.9, 460.5}, {0.99, 921}} {
		if got := quantile(want.p); math.Abs(float64(got)-want.ms) > 0.05*want.ms {
			t.Errorf("quantile %.2f is %d ms, want %.1f", want.p, got, want.ms)
		}
	}
	capped := false
	for seq := 1; seq <= 200; seq++ {
		if got := delay(Faults{DelayMs: 2000, DelayDist: "exponential"}, seq); got == maxDelayMs {
			capped = true
		} else if got > maxDelayMs {
			t.Fatalf("delay %d exceeds the cap", got)
		}
	}
	if !capped {
		t.Fatal("a mean at the cap never reached the cap")
	}

	// Through the handler, the same seed and request number give the same delay, every
	// answer waits its full delay, and the histogram counts every answer.
	configure(t, h, "first", `{"delay_ms":20,"delay_dist":"exponential","seed":7}`)
	configure(t, h, "second", `{"delay_ms":20,"delay_dist":"exponential","seed":7}`)
	configure(t, h, "third", `{"delay_ms":20,"delay_dist":"exponential","seed":8}`)
	start := time.Now()
	for _, namespace := range []string{"first", "second", "third"} {
		if namespace == "second" {
			first := stats(t, h, "first")
			if time.Since(start) < time.Duration(sum(first.Delays))*time.Millisecond {
				t.Fatal("an answer arrived before its delay")
			}
		}
		for i := 0; i < 25; i++ {
			call(h, "GET", "/v1/echo?namespace="+namespace, "")
		}
	}
	first, second, third := stats(t, h, "first"), stats(t, h, "second"), stats(t, h, "third")
	if !slices.Equal(first.Delays, second.Delays) {
		t.Fatalf("the same seed gave different delays: %v vs %v", first.Delays, second.Delays)
	}
	if slices.Equal(first.Delays, third.Delays) {
		t.Fatal("another seed gave the same delays")
	}
	if counted := sum(first.Delays); counted != 25 || first.Completed != 25 {
		t.Fatalf("delays counted %d of %d answers", counted, first.Completed)
	}
}

func TestOrderChainLogsInOrdersQueriesAndCancels(t *testing.T) {
	h := NewHandler()
	if w := call(h, "POST", "/__admin/config?namespace=locked", `{"biz_error_every":-1}`); w.Code != 400 {
		t.Fatalf("negative business error accepted: %d", w.Code)
	}
	if w := call(h, "GET", "/v1/login?namespace=c", ""); w.Code != 404 {
		t.Fatalf("login by GET is not a chain step: %d", w.Code)
	}
	post := func(path, body, token string) *httptest.ResponseRecorder {
		req := httptest.NewRequest("POST", path, strings.NewReader(body))
		if token != "" {
			req.Header.Set("Authorization", "Bearer "+token)
		}
		w := httptest.NewRecorder()
		h.ServeHTTP(w, req)
		return w
	}
	get := func(path, token string) *httptest.ResponseRecorder {
		req := httptest.NewRequest("GET", path, nil)
		req.Header.Set("Authorization", "Bearer "+token)
		w := httptest.NewRecorder()
		h.ServeHTTP(w, req)
		return w
	}
	// Wrong credentials are refused; the right ones return a token every later step needs.
	if w := post("/v1/login?namespace=c", `{"username":"alice","password":"nope"}`, ""); w.Code != 401 {
		t.Fatalf("bad credentials accepted: %d", w.Code)
	}
	w := post("/v1/login?namespace=c", `{"username":"alice","password":"fixture-password"}`, "")
	var login struct {
		Data struct {
			Token string `json:"token"`
		} `json:"data"`
	}
	if err := json.Unmarshal(w.Body.Bytes(), &login); err != nil || w.Code != 200 || login.Data.Token == "" {
		t.Fatalf("login: %d %s", w.Code, w.Body)
	}
	token := login.Data.Token
	if w := post("/v1/orders?namespace=c", `{"symbol":"BTCUSDT"}`, ""); w.Code != 401 {
		t.Fatalf("order without token accepted: %d", w.Code)
	}
	if w := post("/v1/orders?namespace=c", `{"symbol":"BTCUSDT"}`, token); w.Code != 200 || !strings.Contains(w.Body.String(), `"orderId":"o-1"`) {
		t.Fatalf("order: %d %s", w.Code, w.Body)
	}
	// The token is checked before the order id: an unknown order is 404 only with a token.
	if w := get("/v1/orders/o-9?namespace=c", ""); w.Code != 401 {
		t.Fatalf("query without token answered: %d", w.Code)
	}
	if w := get("/v1/orders/o-9?namespace=c", token); w.Code != 404 {
		t.Fatalf("unknown order found: %d", w.Code)
	}
	if w := get("/v1/orders/o-1?namespace=c", token); w.Code != 200 || !strings.Contains(w.Body.String(), `"NEW"`) {
		t.Fatalf("query: %d %s", w.Code, w.Body)
	}
	if w := post("/v1/orders/o-1/cancel?namespace=c", "", token); w.Code != 200 || !strings.Contains(w.Body.String(), `"CANCELLED"`) {
		t.Fatalf("cancel: %d %s", w.Code, w.Body)
	}
	// A second cancel is an HTTP 200 with a business code, and the order stays cancelled.
	if w := post("/v1/orders/o-1/cancel?namespace=c", "", token); w.Code != 200 || !strings.Contains(w.Body.String(), `"code":409001`) {
		t.Fatalf("second cancel: %d %s", w.Code, w.Body)
	}
	chain := stats(t, h, "c").Chain
	if chain.Received != (ChainSteps{Login: 2, Order: 2, Query: 3, Cancel: 2}) ||
		chain.Answered != (ChainSteps{Login: 1, Order: 1, Query: 1, Cancel: 1}) ||
		chain.BadCredentials != 1 || chain.Unauthorized != 2 || chain.NotFound != 1 || chain.AlreadyCancelled != 1 {
		t.Fatalf("chain truth %+v", chain)
	}

	// Every second order attempt fails with a business code; the others create orders.
	configure(t, h, "f", `{"biz_error_every":2}`)
	w = post("/v1/login?namespace=f", `{"username":"alice","password":"fixture-password"}`, "")
	json.Unmarshal(w.Body.Bytes(), &login)
	for attempt, want := range []string{`"orderId":"o-1"`, `"code":1001`, `"orderId":"o-2"`} {
		if w := post("/v1/orders?namespace=f", `{}`, login.Data.Token); w.Code != 200 || !strings.Contains(w.Body.String(), want) {
			t.Fatalf("order attempt %d: %d %s", attempt+1, w.Code, w.Body)
		}
	}
	if chain := stats(t, h, "f").Chain; chain.Received.Order != 3 || chain.Answered.Order != 2 || chain.BizError != 1 {
		t.Fatalf("faulty chain truth %+v", chain)
	}
}

func TestChainAuthenticatesWithJWTOrAPIKeyAndRejectsOtherModes(t *testing.T) {
	h := NewHandler()
	for _, invalid := range []string{`{"auth_mode":"basic"}`, `{"auth_fault_every":-1}`, `{"auth_mode":"bearer","auth_fault_every":1}`, `{"auth_fault_every":1}`} {
		if w := call(h, "POST", "/__admin/config?namespace=locked", invalid); w.Code != 400 {
			t.Fatalf("%s accepted: %d", invalid, w.Code)
		}
	}
	// JWT: the login hands out a signed token the Mock verifies; an expired one and a
	// tampered one are refused, and so is a token of another mode.
	configure(t, h, "jwt", `{"auth_mode":"jwt","auth_fault_every":2}`)
	login := func() string {
		w := call(h, "POST", "/v1/login?namespace=jwt", `{"username":"alice","password":"fixture-password"}`)
		var body struct {
			Data struct {
				Token string `json:"token"`
			} `json:"data"`
		}
		if err := json.Unmarshal(w.Body.Bytes(), &body); err != nil || body.Data.Token == "" {
			t.Fatalf("login: %d %s", w.Code, w.Body)
		}
		return body.Data.Token
	}
	order := func(header, value string) int {
		req := httptest.NewRequest("POST", "/v1/orders?namespace=jwt", strings.NewReader(`{}`))
		req.Header.Set(header, value)
		w := httptest.NewRecorder()
		h.ServeHTTP(w, req)
		return w.Code
	}
	if token := login(); strings.Count(token, ".") != 2 || !validJWT(token, time.Now().Unix()) {
		t.Fatalf("not a JWT: %s", token)
	} else if order("Authorization", "Bearer "+token) != 200 || order("X-API-Key", token) != 401 ||
		order("Authorization", "Bearer "+token+"x") != 401 {
		t.Fatal("a signed JWT was not the only accepted credential")
	}
	// The second login's JWT is already expired: the Mock counts the fault and refuses it.
	expired := login()
	if order("Authorization", "Bearer "+expired) != 401 || validJWT(expired, time.Now().Unix()) {
		t.Fatal("an expired JWT was accepted")
	}
	chain := stats(t, h, "jwt").Chain
	if chain.AuthFault != 1 || chain.Unauthorized != 3 || chain.Answered.Login != 2 || chain.Answered.Order != 1 {
		t.Fatalf("jwt truth %+v", chain)
	}

	// API key: the credential travels in X-API-Key; a bearer header is not accepted, and
	// every second key is revoked when issued.
	configure(t, h, "key", `{"auth_mode":"apikey","auth_fault_every":2}`)
	w := call(h, "POST", "/v1/login?namespace=key", `{"username":"alice","password":"fixture-password"}`)
	var body struct {
		Data struct {
			Token string `json:"token"`
		} `json:"data"`
	}
	json.Unmarshal(w.Body.Bytes(), &body)
	post := func(path, header, value string) int {
		req := httptest.NewRequest("POST", path, strings.NewReader(`{}`))
		if header != "" {
			req.Header.Set(header, value)
		}
		recorder := httptest.NewRecorder()
		h.ServeHTTP(recorder, req)
		return recorder.Code
	}
	if post("/v1/orders?namespace=key", "X-API-Key", body.Data.Token) != 200 ||
		post("/v1/orders?namespace=key", "Authorization", "Bearer "+body.Data.Token) != 401 {
		t.Fatal("an API key was not the only accepted credential")
	}
	w = call(h, "POST", "/v1/login?namespace=key", `{"username":"alice","password":"fixture-password"}`)
	json.Unmarshal(w.Body.Bytes(), &body)
	if post("/v1/orders?namespace=key", "X-API-Key", body.Data.Token) != 401 {
		t.Fatal("a revoked API key was accepted")
	}
	if chain := stats(t, h, "key").Chain; chain.AuthFault != 1 || chain.Unauthorized != 2 {
		t.Fatalf("api key truth %+v", chain)
	}
}

func TestWatchedHeadersAreCountedByStep(t *testing.T) {
	h := NewHandler()
	for _, invalid := range []string{
		`{"watch_headers":["X Tenant"]}`, `{"watch_headers":["X-Tenant","x-tenant"]}`,
		`{"watch_headers":["a","b","c","d","e","f","g","h","i"]}`,
	} {
		if w := call(h, "POST", "/__admin/config?namespace=locked", invalid); w.Code != 400 {
			t.Fatalf("%s accepted: %d", invalid, w.Code)
		}
	}
	configure(t, h, "watch", `{"watch_headers":["X-Tenant","x-trace"]}`)
	// Names are case-insensitive: the second spelling of the same header is a duplicate.
	loginWith := func(headers map[string]string) {
		req := httptest.NewRequest("POST", "/v1/login?namespace=watch", strings.NewReader(`{"password":"fixture-password"}`))
		for name, value := range headers {
			req.Header.Set(name, value)
		}
		w := httptest.NewRecorder()
		h.ServeHTTP(w, req)
		if w.Code != 200 {
			t.Fatalf("login with %v: %d", headers, w.Code)
		}
	}
	loginWith(map[string]string{"x-tenant": "demo"})
	loginWith(map[string]string{"X-TENANT": "demo", "X-Trace": "t-2"})
	if headers := stats(t, h, "watch").Chain.Headers; !reflect.DeepEqual(headers, map[string]map[string]int{
		"login": {"X-Tenant": 2, "X-Trace": 1},
	}) {
		t.Fatalf("watched headers %+v", headers)
	}
	// Without watched headers the Mock records nothing about them.
	configure(t, h, "plain", `{}`)
	call(h, "POST", "/v1/login?namespace=plain", `{"password":"fixture-password"}`)
	if headers := stats(t, h, "plain").Chain.Headers; headers != nil {
		t.Fatalf("unwatched headers recorded: %+v", headers)
	}
}

func TestBusinessFailuresByChanceAreSeededAndNearTheRate(t *testing.T) {
	h := NewHandler()
	if w := call(h, "POST", "/__admin/config?namespace=locked", `{"biz_error_rate_bp":10001}`); w.Code != 400 {
		t.Fatalf("rate above 100%% accepted: %d", w.Code)
	}
	// Every order attempt draws its failure from the seeded rate, so the same seed gives
	// the same failures in another namespace and another seed gives other ones.
	failures := func(namespace, seed string) int {
		configure(t, h, namespace, `{"biz_error_rate_bp":5000,"seed":`+seed+`}`)
		w := call(h, "POST", "/v1/login?namespace="+namespace, `{"password":"fixture-password"}`)
		var login struct {
			Data struct {
				Token string `json:"token"`
			} `json:"data"`
		}
		json.Unmarshal(w.Body.Bytes(), &login)
		failed := 0
		for attempt := 1; attempt <= 1000; attempt++ {
			req := httptest.NewRequest("POST", "/v1/orders?namespace="+namespace, strings.NewReader(`{}`))
			req.Header.Set("Authorization", "Bearer "+login.Data.Token)
			w := httptest.NewRecorder()
			h.ServeHTTP(w, req)
			if strings.Contains(w.Body.String(), `"code":1001`) {
				failed++
			}
		}
		return failed
	}
	// A fresh namespace with the same seed repeats the draws; another seed does not.
	first := failures("a", "1")
	if first < 440 || first > 560 {
		t.Fatalf("1000 attempts at 50%% failed %d times", first)
	}
	if repeated := failures("b", "1"); repeated != first {
		t.Fatalf("the same seed failed %d times, then %d", first, repeated)
	}
	if other := failures("c", "2"); other == first {
		t.Fatal("another seed gave the same failures")
	}
	if chain := stats(t, h, "a").Chain; chain.BizError != first || chain.Received.Order != 1000 {
		t.Fatalf("chance truth %+v", chain)
	}
}

func TestTLSServesWithAThrowawayAuthorityAndCountsIt(t *testing.T) {
	h := NewHandler().(*Handler)
	if len(h.AuthorityPEM()) != 0 {
		t.Fatal("a plaintext Mock handed out an authority")
	}
	server := httptest.NewUnstartedServer(h)
	secure, err := h.TLSListener(server.Listener)
	if err != nil {
		t.Fatal(err)
	}
	server.Listener = secure
	server.Start()
	defer server.Close()
	origin := strings.Replace(server.URL, "http://", "https://", 1)
	authority := x509.NewCertPool()
	if !authority.AppendCertsFromPEM(h.AuthorityPEM()) {
		t.Fatal("the authority is not a certificate")
	}
	// A client that trusts the authority verifies the certificate for 127.0.0.1 and is
	// served; a client that trusts nothing is refused with an unknown authority.
	// Every request opens a connection of its own, so its handshake is counted before its
	// response arrives and nothing is counted later behind the test's back.
	client := func(roots *x509.CertPool) *http.Client {
		return &http.Client{Transport: &http.Transport{
			TLSClientConfig:   &tls.Config{RootCAs: roots, MinVersion: tls.VersionTLS12},
			DisableKeepAlives: true,
		}}
	}
	trusting := client(authority)
	for range 2 {
		response, err := trusting.Get(origin + "/v1/echo?namespace=secure")
		if err != nil || response.StatusCode != 200 {
			t.Fatalf("trusted request: %v %v", err, response)
		}
		response.Body.Close()
	}
	// A refused handshake never counts: a client that trusts nothing and one that asks for
	// another name give up during the handshake, and plaintext HTTP on the TLS port is
	// answered with Go's own 400 without one. The two echo requests arrived first, each on
	// a connection whose handshake completed.
	before := h.handshakes()
	if before != 2 {
		t.Fatalf("%d handshakes carried the echo requests", before)
	}
	if _, err := client(x509.NewCertPool()).Get(origin + "/v1/echo?namespace=secure"); err == nil ||
		!strings.Contains(err.Error(), "certificate") {
		t.Fatalf("an untrusted certificate was accepted: %v", err)
	}
	// The same certificate under another name does not verify either.
	if _, err := trusting.Get(strings.Replace(origin, "127.0.0.1", "localhost", 1) + "/v1/echo?namespace=secure"); err == nil {
		t.Fatal("the certificate verified for a name it was not issued for")
	}
	plain := &http.Client{Transport: &http.Transport{}}
	response, err := plain.Get(strings.Replace(origin, "https://", "http://", 1) + "/v1/echo?namespace=secure")
	if err != nil || response.StatusCode != 400 {
		t.Fatalf("plaintext on the TLS port: %v %v", err, response)
	}
	response.Body.Close()
	if after := h.handshakes(); after != before {
		t.Fatalf("%d handshakes before the refusals, %d after", before, after)
	}
	response, err = trusting.Get(origin + "/__admin/stats?namespace=secure")
	if err != nil {
		t.Fatal(err)
	}
	defer response.Body.Close()
	var truth Counts
	json.NewDecoder(response.Body).Decode(&truth)
	// The stats request's own connection makes the third handshake, which the stats
	// already count, and every request arrived over TLS 1.2 or later.
	if truth.Tls.Handshakes != 3 || truth.Tls.BusinessRequests != 2 || h.handshakes() != 3 || truth.Received != 2 {
		t.Fatalf("tls truth %+v, counter %d, received %d", truth.Tls, h.handshakes(), truth.Received)
	}
	for version, count := range truth.Tls.Requests {
		if (version != "1.2" && version != "1.3") || count != 3 {
			t.Fatalf("tls truth %+v", truth.Tls)
		}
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

func TestConfigRejectsExtraContent(t *testing.T) {
	h := NewHandler()
	for _, body := range []string{"null", "{}{}", "{} invalid", "{}" + strings.Repeat(" ", 2048)} {
		if w := call(h, "POST", "/__admin/config?namespace=ambiguous", body); w.Code != 400 {
			t.Errorf("invalid config of length %d returned %d", len(body), w.Code)
		}
	}
}

func TestCanceledEchoDoesNotRecordACompletedDelay(t *testing.T) {
	h := NewHandler()
	configure(t, h, "cancel", `{"delay_ms":200}`)
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	request := httptest.NewRequest("GET", "/v1/echo?namespace=cancel", nil).WithContext(ctx)
	h.ServeHTTP(httptest.NewRecorder(), request)
	counts := stats(t, h, "cancel")
	if counts.Completed != 1 || sum(counts.Delays) != 0 || len(counts.Statuses) != 0 {
		t.Fatal("a canceled request was counted as a delayed response")
	}
}

func TestCredentialIsBoundToItsModeAndNamespace(t *testing.T) {
	h := NewHandler()
	for _, mode := range []string{"bearer", "jwt", "apikey"} {
		name := mode + "-one"
		for _, ns := range []string{name, mode + "-two"} {
			configure(t, h, ns, fmt.Sprintf(`{"auth_mode":"%s"}`, mode))
		}
		response := call(h, "POST", "/v1/login?namespace="+name, `{"password":"fixture-password"}`)
		var login struct{ Data struct{ Token string } }
		if json.Unmarshal(response.Body.Bytes(), &login) != nil || login.Data.Token == "" {
			t.Fatal("missing login token")
		}
		post := func(ns string, auth ...string) int {
			r := httptest.NewRequest("POST", "/v1/orders?namespace="+ns, nil)
			header := "Authorization"
			if mode == "apikey" {
				header = "X-Api-Key"
			}
			for _, value := range auth {
				r.Header.Add(header, value)
			}
			w := httptest.NewRecorder()
			h.ServeHTTP(w, r)
			return w.Code
		}
		token := login.Data.Token
		if mode != "apikey" {
			if post(name, token) != 401 {
				t.Errorf("%s accepted a bare token", mode)
			}
			token = "Bearer " + token
		}
		if post(name, token) != 200 || post(name, token, token) != 401 {
			t.Errorf("%s did not require one credential", mode)
		}
		if post(mode+"-two", token) != 401 {
			t.Errorf("%s credential crossed namespaces", mode)
		}
	}
}

func TestCountsSnapshotOwnsItsMutableData(t *testing.T) {
	s := NewHandler().(*Handler).space("snapshot")
	s.counts.Chain.Headers = map[string]map[string]int{"login": {"X-Trace": 1}}
	s.counts.Tls.Requests = map[string]int{"1.3": 1}
	got := s.snapshot()
	s.counts.Chain.Headers["login"]["X-Trace"]++
	s.counts.Chain.Headers["order"] = map[string]int{"X-Trace": 1}
	s.counts.Tls.Requests["1.3"]++
	s.counts.Delays[0]++
	s.counts.Statuses["200"]++
	if got.Chain.Headers["login"]["X-Trace"] != 1 || len(got.Chain.Headers) != 1 || got.Tls.Requests["1.3"] != 1 || got.Delays[0] != 0 || len(got.Statuses) != 0 {
		t.Fatal("stats changed after the namespace lock was released")
	}
}
