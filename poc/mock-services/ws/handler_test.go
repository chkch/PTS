package mockws

import (
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"reflect"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/gorilla/websocket"
)

func serve(t *testing.T) (base, admin string) {
	t.Helper()
	server := httptest.NewServer(NewHandler())
	t.Cleanup(server.Close)
	return "ws://" + strings.TrimPrefix(server.URL, "http://"), server.URL
}

func dial(t *testing.T, base, namespace string) *websocket.Conn {
	t.Helper()
	conn, _, err := websocket.DefaultDialer.Dial(base+"/v1/ws?namespace="+namespace, nil)
	if err != nil {
		t.Fatalf("dial: %v", err)
	}
	t.Cleanup(func() { conn.Close() })
	return conn
}

func send(t *testing.T, conn *websocket.Conn, message string) {
	t.Helper()
	if err := conn.WriteMessage(websocket.TextMessage, []byte(message)); err != nil {
		t.Fatalf("send %s: %v", message, err)
	}
}

func receive(t *testing.T, conn *websocket.Conn) map[string]any {
	t.Helper()
	conn.SetReadDeadline(time.Now().Add(3 * time.Second))
	_, data, err := conn.ReadMessage()
	if err != nil {
		t.Fatalf("receive: %v", err)
	}
	var message map[string]any
	if err := json.Unmarshal(data, &message); err != nil {
		t.Fatalf("decode %s: %v", data, err)
	}
	return message
}

func stats(t *testing.T, admin, namespace string) Stats {
	t.Helper()
	response, err := http.Get(admin + "/__admin/stats?namespace=" + namespace)
	if err != nil || response.StatusCode != 200 {
		t.Fatalf("stats: %v %v", err, response)
	}
	defer response.Body.Close()
	var got Stats
	if err := json.NewDecoder(response.Body).Decode(&got); err != nil {
		t.Fatalf("decode stats: %v", err)
	}
	return got
}

func configure(t *testing.T, admin, namespace, body string) int {
	t.Helper()
	response, err := http.Post(admin+"/__admin/config?namespace="+namespace, "application/json", strings.NewReader(body))
	if err != nil {
		t.Fatalf("config: %v", err)
	}
	defer response.Body.Close()
	return response.StatusCode
}

func login(t *testing.T, conn *websocket.Conn) {
	t.Helper()
	send(t, conn, `{"type":"login","token":"fixture-token"}`)
	if got := receive(t, conn); got["type"] != "login_ok" {
		t.Fatalf("expected login_ok, got %v", got)
	}
}

func sum(values []int) int {
	total := 0
	for _, value := range values {
		total += value
	}
	return total
}

// emptyStats is the truth of a namespace nothing happened in: its delays are a histogram
// with one bin per millisecond, all zero.
func emptyStats() Stats {
	return Stats{Delays: make([]int, maxDelayMs+1)}
}

// withoutRamp drops the connect timing, which a test of its own asserts.
func withoutRamp(s Stats) Stats {
	s.Connect = ConnectCounts{}
	return s
}

func expectClose(t *testing.T, conn *websocket.Conn, code int) {
	t.Helper()
	conn.SetReadDeadline(time.Now().Add(3 * time.Second))
	if _, _, err := conn.ReadMessage(); !websocket.IsCloseError(err, code) {
		t.Fatalf("expected close %d, got %v", code, err)
	}
}

func TestLoginSubscribeAckSequenceAndHeartbeat(t *testing.T) {
	base, admin := serve(t)
	conn := dial(t, base, "seq")
	login(t, conn)
	send(t, conn, `{"type":"subscribe","channel":"orders"}`)
	if got := receive(t, conn); got["type"] != "subscribe_ok" || got["channel"] != "orders" {
		t.Fatalf("expected subscribe_ok, got %v", got)
	}
	for n := 1; n <= 2; n++ {
		send(t, conn, `{"type":"msg","n":`+string(rune('0'+n))+`}`)
		if got := receive(t, conn); got["type"] != "ack" || got["seq"] != float64(n) || got["n"] != float64(n) {
			t.Fatalf("expected ack %d, got %v", n, got)
		}
	}
	if err := conn.WriteControl(websocket.PingMessage, []byte("hb"), time.Now().Add(time.Second)); err != nil {
		t.Fatalf("ping: %v", err)
	}
	// Control frames are dispatched inside a read, never returned by it.
	pongs := make(chan string, 1)
	conn.SetPongHandler(func(data string) error { pongs <- data; return nil })
	go func() {
		conn.SetReadDeadline(time.Now().Add(3 * time.Second))
		conn.ReadMessage()
	}()
	select {
	case data := <-pongs:
		if data != "hb" {
			t.Fatalf("expected pong payload hb, got %q", data)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("expected pong")
	}
	want := emptyStats()
	want.Connections.Accepted = 1
	want.Messages.Received = 4
	want.Messages.Login = 1
	want.Messages.Subscribe = 1
	want.Messages.Client = 2
	want.Acks.Sent = 2
	want.Heartbeat.ClientPings = 1
	want.Heartbeat.PongsSent = 1
	if got := stats(t, admin, "seq"); !reflect.DeepEqual(withoutRamp(got), want) {
		t.Fatalf("stats mismatch:\n got %#v\nwant %#v", got, want)
	}
}

func TestMessagesBeforeLoginAndBadTokenAreRejected(t *testing.T) {
	base, admin := serve(t)
	conn := dial(t, base, "auth")
	send(t, conn, `{"type":"msg","n":1}`)
	if got := receive(t, conn); got["type"] != "error" || got["code"] != "NOT_LOGGED_IN" {
		t.Fatalf("expected NOT_LOGGED_IN, got %v", got)
	}
	send(t, conn, `{"type":"login","token":"bad"}`)
	if got := receive(t, conn); got["code"] != "AUTH_FAILED" {
		t.Fatalf("expected AUTH_FAILED, got %v", got)
	}
	expectClose(t, conn, CloseAuthFailed)
	// A second connection is accepted without changing the authentication truth.
	dial(t, base, "auth")

	want := emptyStats()
	want.Connections.Accepted = 2
	want.Connections.Closed = 1
	want.Connections.AuthFailed = 1
	// A rejected login is still a login attempt; the message before it is received but not
	// counted as client traffic.
	want.Messages.Received = 2
	want.Messages.Login = 1
	if got := stats(t, admin, "auth"); !reflect.DeepEqual(withoutRamp(got), want) {
		t.Fatalf("stats mismatch:\n got %#v\nwant %#v", got, want)
	}
}

func TestFaultsDropDuplicateAndServerClose(t *testing.T) {
	base, admin := serve(t)
	if code := configure(t, admin, "fault", `{"drop_every":2,"duplicate_every":3,"close_after":5}`); code != 200 {
		t.Fatalf("config status %d", code)
	}
	conn := dial(t, base, "fault")
	login(t, conn)
	for n := 1; n <= 5; n++ {
		send(t, conn, `{"type":"msg","n":`+string(rune('0'+n))+`}`)
	}
	conn.SetReadDeadline(time.Now().Add(3 * time.Second))
	var seqs []float64
	for {
		_, data, err := conn.ReadMessage()
		if websocket.IsCloseError(err, CloseServerFault) {
			break
		}
		if err != nil {
			t.Fatalf("expected close %d, got %v", CloseServerFault, err)
		}
		var message map[string]any
		if err := json.Unmarshal(data, &message); err != nil {
			t.Fatalf("decode %s: %v", data, err)
		}
		seqs = append(seqs, message["seq"].(float64))
	}
	// 2 and 4 are dropped, 3 is sent twice, 5 arrives before the server closes.
	if want := []float64{1, 3, 3, 5}; !reflect.DeepEqual(seqs, want) {
		t.Fatalf("received %v, want %v", seqs, want)
	}
	want := emptyStats()
	want.Connections.Accepted = 1
	want.Connections.Closed = 1
	want.Connections.ServerClosed = 1
	want.Messages.Received = 6
	want.Messages.Login = 1
	want.Messages.Client = 5
	want.Acks.Sent = 4
	want.Acks.Dropped = 2
	want.Acks.Duplicated = 1
	if got := stats(t, admin, "fault"); !reflect.DeepEqual(withoutRamp(got), want) {
		t.Fatalf("stats mismatch:\n got %#v\nwant %#v", got, want)
	}
}

func TestFaultReorderHoldsAnAckUntilTheNextMessage(t *testing.T) {
	base, admin := serve(t)
	if code := configure(t, admin, "reorder", `{"reorder_every":2}`); code != 200 {
		t.Fatalf("config status %d", code)
	}
	conn := dial(t, base, "reorder")
	login(t, conn)
	var seqs []float64
	// Every second ack is held until the next message and sent after that message's ack,
	// so message n is answered by the acks of n-1 and n for odd n, and by none for even n.
	for n, answers := range []int{1, 0, 2, 0, 2} {
		send(t, conn, `{"type":"msg","n":`+string(rune('0'+n+1))+`}`)
		for range answers {
			seqs = append(seqs, receive(t, conn)["seq"].(float64))
		}
	}
	if want := []float64{1, 3, 2, 5, 4}; !reflect.DeepEqual(seqs, want) {
		t.Fatalf("received %v, want %v", seqs, want)
	}
	want := emptyStats()
	want.Connections.Accepted = 1
	want.Messages.Received = 6
	want.Messages.Login = 1
	want.Messages.Client = 5
	want.Acks.Sent = 5
	want.Acks.Reordered = 2
	if got := stats(t, admin, "reorder"); !reflect.DeepEqual(withoutRamp(got), want) {
		t.Fatalf("stats mismatch:\n got %#v\nwant %#v", got, want)
	}

	// Every ack is held; one still held when the connection ends counts as dropped.
	if code := configure(t, admin, "lost", `{"reorder_every":1}`); code != 200 {
		t.Fatalf("config status %d", code)
	}
	conn = dial(t, base, "lost")
	login(t, conn)
	for n := 1; n <= 3; n++ {
		send(t, conn, `{"type":"msg","n":`+string(rune('0'+n))+`}`)
		if n == 2 {
			receive(t, conn)
			receive(t, conn)
		}
	}
	conn.Close()
	deadline := time.Now().Add(3 * time.Second)
	for {
		got := stats(t, admin, "lost")
		if got.Connections.Closed == 1 {
			want = emptyStats()
			want.Connections.Accepted = 1
			want.Connections.Closed = 1
			want.Messages.Received = 4
			want.Messages.Login = 1
			want.Messages.Client = 3
			want.Acks.Sent = 2
			want.Acks.Dropped = 1
			want.Acks.Reordered = 1
			if !reflect.DeepEqual(withoutRamp(got), want) {
				t.Fatalf("stats mismatch:\n got %#v\nwant %#v", got, want)
			}
			break
		}
		if time.Now().After(deadline) {
			t.Fatalf("connection end not counted: %#v", got)
		}
		time.Sleep(10 * time.Millisecond)
	}
}

func TestConfigLocksAfterFirstConnectionAndValidatesInput(t *testing.T) {
	base, admin := serve(t)
	if code := configure(t, admin, "lock", `{"drop_every":-1}`); code != 400 {
		t.Fatalf("negative fault accepted: %d", code)
	}
	if code := configure(t, admin, "lock", `{"unknown":1}`); code != 400 {
		t.Fatalf("unknown field accepted: %d", code)
	}
	dial(t, base, "lock")
	if code := configure(t, admin, "lock", `{"drop_every":2}`); code != 409 {
		t.Fatalf("config after connection: %d", code)
	}
}

func TestConnectionsHaveIndependentSequences(t *testing.T) {
	base, admin := serve(t)
	for range 2 {
		conn := dial(t, base, "shared")
		login(t, conn)
		send(t, conn, `{"type":"msg","n":1}`)
		if got := receive(t, conn); got["seq"] != float64(1) {
			t.Fatalf("expected seq 1 on a fresh connection, got %v", got)
		}
	}
	if got := stats(t, admin, "shared"); got.Acks.Sent != 2 || got.Connections.Accepted != 2 {
		t.Fatalf("shared namespace acks %d accepted %d", got.Acks.Sent, got.Connections.Accepted)
	}
}

func TestRejectsInvalidNamespaceAndUnknownPaths(t *testing.T) {
	_, admin := serve(t)
	for _, test := range []struct {
		path   string
		status int
	}{
		{"/v1/ws?namespace=Bad", 400},
		{"/v1/ws", 400},
		{"/__admin/stats?namespace=", 400},
		{"/nowhere?namespace=a", 404},
	} {
		response, err := http.Get(admin + test.path)
		if err != nil || response.StatusCode != test.status {
			t.Fatalf("%s: %v %v", test.path, err, response)
		}
		response.Body.Close()
	}
}

func TestDistributedDelayWaitsPerMessageAndIsSeeded(t *testing.T) {
	base, admin := serve(t)
	for _, invalid := range []string{
		`{"delay_dist":"exponential"}`, `{"delay_ms":10,"delay_dist":"normal"}`,
		`{"delay_ms":10,"delay_dist":"exponential","seed":-1}`, `{"delay_ms":2001}`,
	} {
		if code := configure(t, admin, "invalid", invalid); code != 400 {
			t.Fatalf("%s accepted: %d", invalid, code)
		}
	}
	// The first connection of two namespaces draws the same delays for the same seed;
	// another seed gives other delays. Every ack waits its full delay.
	const config = `{"delay_ms":20,"delay_dist":"exponential","seed":3}`
	for namespace, body := range map[string]string{
		"first": config, "again": config,
		"other": `{"delay_ms":20,"delay_dist":"exponential","seed":4}`,
	} {
		if code := configure(t, admin, namespace, body); code != 200 {
			t.Fatalf("config %s: %d", namespace, code)
		}
	}
	start := time.Now()
	for _, namespace := range []string{"first", "again", "other"} {
		conn := dial(t, base, namespace)
		login(t, conn)
		for n := 1; n <= 15; n++ {
			send(t, conn, fmt.Sprintf(`{"type":"msg","n":%d}`, n))
			receive(t, conn)
		}
		conn.Close()
	}
	first, again, other := stats(t, admin, "first"), stats(t, admin, "again"), stats(t, admin, "other")
	if !slices.Equal(first.Delays, again.Delays) {
		t.Fatalf("the same seed gave different delays: %v vs %v", first.Delays, again.Delays)
	}
	if slices.Equal(first.Delays, other.Delays) {
		t.Fatal("another seed gave the same delays")
	}
	if counted := sum(first.Delays); counted != 15 || first.Acks.Sent != 15 {
		t.Fatalf("delays counted %d of %d acks", counted, first.Acks.Sent)
	}
	waited := sum(first.Delays) + sum(again.Delays) + sum(other.Delays)
	if time.Since(start) < time.Duration(waited)*time.Millisecond {
		t.Fatal("an ack arrived before its delay")
	}

	// A drawn delay can round to zero milliseconds; the truth still counts the ack.
	if code := configure(t, admin, "zero", `{"delay_ms":1,"delay_dist":"exponential","seed":1}`); code != 200 {
		t.Fatalf("config zero: %d", code)
	}
	conn := dial(t, base, "zero")
	login(t, conn)
	for n := 1; n <= 20; n++ {
		send(t, conn, fmt.Sprintf(`{"type":"msg","n":%d}`, n))
		receive(t, conn)
	}
	if got := stats(t, admin, "zero"); sum(got.Delays) != 20 || got.Delays[0] == 0 {
		t.Fatalf("zero delays: %d of %d acks counted, %d at 0 ms", sum(got.Delays), got.Acks.Sent, got.Delays[0])
	}

	// A held ack waits its own delay after the next message's ack has been written.
	if code := configure(t, admin, "mixed", `{"reorder_every":2,"delay_ms":10,"delay_dist":"exponential"}`); code != 200 {
		t.Fatalf("config mixed: %d", code)
	}
	conn = dial(t, base, "mixed")
	login(t, conn)
	var seqs []float64
	for n, answers := range []int{1, 0, 2, 0, 2} {
		send(t, conn, fmt.Sprintf(`{"type":"msg","n":%d}`, n+1))
		for range answers {
			seqs = append(seqs, receive(t, conn)["seq"].(float64))
		}
	}
	if want := []float64{1, 3, 2, 5, 4}; !reflect.DeepEqual(seqs, want) {
		t.Fatalf("received %v, want %v", seqs, want)
	}
	if got := stats(t, admin, "mixed"); sum(got.Delays) != 5 || got.Acks.Reordered != 2 {
		t.Fatalf("mixed truth: %d delays, %d reordered", sum(got.Delays), got.Acks.Reordered)
	}
}

func TestTLSServesWithAThrowawayAuthorityAndCountsIt(t *testing.T) {
	h := NewHandler().(*Handler)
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
	base := "wss://" + strings.TrimPrefix(origin, "https://")
	// A client that trusts the authority connects over TLS; one that trusts nothing is refused.
	trusting := websocket.Dialer{TLSClientConfig: &tls.Config{RootCAs: authority, MinVersion: tls.VersionTLS12}}
	conn, _, err := trusting.Dial(base+"/v1/ws?namespace=secure", nil)
	if err != nil {
		t.Fatalf("trusted dial: %v", err)
	}
	defer conn.Close()
	login(t, conn)
	refusing := websocket.Dialer{TLSClientConfig: &tls.Config{RootCAs: x509.NewCertPool()}}
	if _, _, err := refusing.Dial(base+"/v1/ws?namespace=secure", nil); err == nil ||
		!strings.Contains(err.Error(), "certificate") {
		t.Fatalf("an untrusted certificate was accepted: %v", err)
	}
	client := &http.Client{Transport: &http.Transport{
		TLSClientConfig: &tls.Config{RootCAs: authority, MinVersion: tls.VersionTLS12},
	}}
	response, err := client.Get(origin + "/__admin/stats?namespace=secure")
	if err != nil {
		t.Fatal(err)
	}
	defer response.Body.Close()
	var truth Stats
	json.NewDecoder(response.Body).Decode(&truth)
	// Two connections, one for the socket and one for the stats request, both with a
	// completed handshake; every request over a TLS version of 1.2 or later.
	if truth.Tls.Handshakes != 2 || len(truth.Tls.Requests) != 1 || truth.Tls.BusinessRequests != 1 {
		t.Fatalf("tls truth %+v", truth.Tls)
	}
	for version, count := range truth.Tls.Requests {
		if (version != "1.2" && version != "1.3") || count != 2 {
			t.Fatalf("tls truth %+v", truth.Tls)
		}
	}
}

func TestOrderEventsFollowTheAckDecisionAndTicksArriveOnTheirOwn(t *testing.T) {
	base, admin := serve(t)
	for _, invalid := range []string{
		`{"events_per_order":-1}`, `{"events_per_order":101}`, `{"push_every_ms":9}`, `{"push_every_ms":60001}`,
		`{"server_ping_every_ms":9}`,
	} {
		if code := configure(t, admin, "invalid", invalid); code != 400 {
			t.Fatalf("%s accepted: %d", invalid, code)
		}
	}
	// The first order is acked and answered by three events; the second one's ack is
	// dropped and its events still arrive; a message without an order id gets none.
	if code := configure(t, admin, "orders", `{"events_per_order":3,"drop_every":2}`); code != 200 {
		t.Fatalf("config orders: %d", code)
	}
	conn := dial(t, base, "orders")
	login(t, conn)
	send(t, conn, `{"type":"subscribe","channel":"orders"}`)
	if got := receive(t, conn); got["type"] != "subscribe_ok" {
		t.Fatalf("expected subscribe_ok, got %v", got)
	}
	for n, order := range []string{"o-1", "o-2", ""} {
		message := fmt.Sprintf(`{"type":"msg","n":%d`, n+1)
		if order != "" {
			message += `,"clientOrderId":"` + order + `"`
		}
		send(t, conn, message+"}")
	}
	var got []string
	for range 8 {
		message := receive(t, conn)
		if message["type"] == "ack" {
			got = append(got, "ack")
			continue
		}
		got = append(got, fmt.Sprintf("%s:%v:%v", message["event"], message["clientOrderId"], message["eseq"]))
	}
	want := []string{
		"ack", "accepted:o-1:1", "partial_fill:o-1:2", "filled:o-1:3",
		"accepted:o-2:4", "partial_fill:o-2:5", "filled:o-2:6", "ack",
	}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("received %v, want %v", got, want)
	}
	if truth := stats(t, admin, "orders"); truth.Events != (EventCounts{Orders: 2, Accepted: 2, PartialFill: 2, Filled: 2}) ||
		truth.Acks.Sent != 2 || truth.Acks.Dropped != 1 {
		t.Fatalf("order truth %+v, acks %+v", truth.Events, truth.Acks)
	}

	// A subscribed connection receives a tick every interval, numbered like every event;
	// the ticks stop when the connection ends.
	if code := configure(t, admin, "ticks", `{"push_every_ms":20}`); code != 200 {
		t.Fatalf("config ticks: %d", code)
	}
	conn = dial(t, base, "ticks")
	login(t, conn)
	send(t, conn, `{"type":"subscribe","channel":"orders"}`)
	receive(t, conn)
	conn.SetReadDeadline(time.Now().Add(250 * time.Millisecond))
	ticks := 0
	for {
		_, data, err := conn.ReadMessage()
		if err != nil {
			break
		}
		var message map[string]any
		if json.Unmarshal(data, &message) != nil || message["event"] != "tick" ||
			message["eseq"] != float64(ticks+1) {
			t.Fatalf("tick %d was %s", ticks+1, data)
		}
		ticks++
	}
	if ticks < 8 {
		t.Fatalf("only %d ticks in 250 ms", ticks)
	}
	conn.Close()
	for deadline := time.Now().Add(3 * time.Second); ; time.Sleep(10 * time.Millisecond) {
		if stats(t, admin, "ticks").Connections.Closed == 1 || time.Now().After(deadline) {
			break
		}
	}
	settled := stats(t, admin, "ticks").Events.Ticks
	time.Sleep(100 * time.Millisecond)
	if truth := stats(t, admin, "ticks").Events.Ticks; truth != settled || settled < ticks {
		t.Fatalf("ticks kept flowing after the close: %d, then %d; the client saw %d", settled, truth, ticks)
	}
}

func TestServerHeartbeatIsAnsweredAndCounted(t *testing.T) {
	base, admin := serve(t)
	if code := configure(t, admin, "ping", `{"server_ping_every_ms":50}`); code != 200 {
		t.Fatalf("config ping: %d", code)
	}
	conn := dial(t, base, "ping")
	login(t, conn)
	// The heartbeat starts with the login. The client answers each Ping while it reads,
	// so every Ping delivered is answered; the Mock counts both sides.
	conn.SetReadDeadline(time.Now().Add(260 * time.Millisecond))
	for {
		if _, _, err := conn.ReadMessage(); err != nil {
			break
		}
	}
	if truth := stats(t, admin, "ping").Heartbeat; truth.ServerPings < 3 || truth.PongsReceived < 3 ||
		truth.ServerPings-truth.PongsReceived > 1 {
		t.Fatalf("heartbeat truth %+v", truth)
	}
	// The heartbeat stops with the connection.
	conn.Close()
	for deadline := time.Now().Add(3 * time.Second); ; time.Sleep(10 * time.Millisecond) {
		if stats(t, admin, "ping").Connections.Closed == 1 || time.Now().After(deadline) {
			break
		}
	}
	settled := stats(t, admin, "ping").Heartbeat.ServerPings
	time.Sleep(120 * time.Millisecond)
	if truth := stats(t, admin, "ping").Heartbeat.ServerPings; truth != settled {
		t.Fatalf("pings kept coming after the close: %d, then %d", settled, truth)
	}
}

func TestRetryEndsAtLoginArrivalAndConsumesTheCloseOnce(t *testing.T) {
	closed := time.Unix(1000, 0)
	ns := &namespace{
		closedAt: map[string]time.Time{"c": closed},
		closes:   map[string]int{"c": 1},
	}
	// A frame read before this close must not claim it, even if the lock was busy.
	ns.recordRetry("c", closed.Add(-time.Millisecond))
	ns.recordRetry("c", closed.Add(251*time.Millisecond))
	ns.recordRetry("c", closed.Add(900*time.Millisecond))
	if got := ns.snapshot().Retries; len(got) != 1 || got[0] != (RetryCounts{Count: 1, MinMs: 251, MaxMs: 251}) {
		t.Fatalf("unexpected retry measurements %+v", got)
	}
}

func TestRetriesAreTimedByClientFromTheServersClose(t *testing.T) {
	base, admin := serve(t)
	if code := configure(t, admin, "retry", `{"close_after":1}`); code != 200 {
		t.Fatalf("config retry: %d", code)
	}
	// The server closes the connection after every message; the same client logs in again
	// 300 ms and then 600 ms later, and the Mock times both retries itself.
	loginAs := func(conn *websocket.Conn) {
		t.Helper()
		send(t, conn, `{"type":"login","token":"fixture-token","client":"c-7"}`)
		if got := receive(t, conn); got["type"] != "login_ok" {
			t.Fatalf("expected login_ok, got %v", got)
		}
	}
	for _, pause := range []time.Duration{0, 300 * time.Millisecond, 600 * time.Millisecond} {
		time.Sleep(pause)
		conn := dial(t, base, "retry")
		loginAs(conn)
		send(t, conn, `{"type":"msg","n":1}`)
		receive(t, conn)
		expectClose(t, conn, CloseServerFault)
	}
	retries := stats(t, admin, "retry").Retries
	if len(retries) != 2 || retries[0].Count != 1 || retries[1].Count != 1 {
		t.Fatalf("retries %+v", retries)
	}
	for index, wait := range []int64{300, 600} {
		if retries[index].MinMs < wait || retries[index].MaxMs > wait+80 {
			t.Fatalf("retry %d took %d–%d ms, want about %d", index+1, retries[index].MinMs, retries[index].MaxMs, wait)
		}
	}
	// A login without a client name is never a retry.
	if code := configure(t, admin, "nameless", `{"close_after":1}`); code != 200 {
		t.Fatalf("config nameless: %d", code)
	}
	for range 2 {
		conn := dial(t, base, "nameless")
		login(t, conn)
		send(t, conn, `{"type":"msg","n":1}`)
		receive(t, conn)
		expectClose(t, conn, CloseServerFault)
	}
	if truth := stats(t, admin, "nameless"); truth.Retries != nil || truth.Connections.ServerClosed != 2 {
		t.Fatalf("nameless retries %+v, closes %d", truth.Retries, truth.Connections.ServerClosed)
	}
}

func TestConnectionsAreCountedBySecondOfTheRamp(t *testing.T) {
	base, admin := serve(t)
	// One connection, then two a second later, then two more a second after that.
	for _, group := range []struct {
		pause time.Duration
		count int
	}{
		{0, 1}, {1050 * time.Millisecond, 2}, {1000 * time.Millisecond, 2},
	} {
		time.Sleep(group.pause)
		for range group.count {
			dial(t, base, "ramp")
		}
	}
	deadline := time.Now().Add(3 * time.Second)
	for {
		got := stats(t, admin, "ramp")
		if got.Connections.Accepted == 5 {
			if want := []int{1, 2, 2}; !reflect.DeepEqual(got.Connect.Ramp, want) {
				t.Fatalf("ramp %v, want %v", got.Connect.Ramp, want)
			}
			if span := got.Connect.LastMs - got.Connect.FirstMs; span < 1950 || span > 2600 {
				t.Fatalf("the ramp spanned %d ms", span)
			}
			return
		}
		if time.Now().After(deadline) {
			t.Fatalf("only %d connections accepted", got.Connections.Accepted)
		}
		time.Sleep(10 * time.Millisecond)
	}
}

func TestConfigRejectsExtraContentAndForeignOrigins(t *testing.T) {
	base, admin := serve(t)
	for _, body := range []string{"null", "{}{}", "{} invalid", "{}" + strings.Repeat(" ", 2048)} {
		if code := configure(t, admin, "ambiguous", body); code != 400 {
			t.Errorf("invalid config of length %d returned %d", len(body), code)
		}
	}
	conn, response, err := websocket.DefaultDialer.Dial(base+"/v1/ws?namespace=origin", http.Header{"Origin": {"https://other.invalid"}})
	if err == nil {
		conn.Close()
		t.Fatal("accepted foreign browser origin")
	}
	if response == nil || response.StatusCode != http.StatusForbidden {
		t.Fatalf("foreign origin result %v", err)
	}
	response.Body.Close()
	if code := configure(t, admin, "origin", "{}"); code != 200 {
		t.Fatalf("failed upgrade locked namespace: %d", code)
	}
}

func TestSessionCannotStartMultipleTickOrHeartbeatLoops(t *testing.T) {
	base, admin := serve(t)
	if configure(t, admin, "one", `{"server_ping_every_ms":5000,"push_every_ms":5000}`) != 200 {
		t.Fatal("configuration failed")
	}
	conn := dial(t, base, "one")
	login(t, conn)
	send(t, conn, `{"type":"login","token":"fixture-token","client":"different"}`)
	if msg := receive(t, conn); msg["code"] != "ALREADY_LOGGED_IN" {
		t.Fatalf("second login: %v", msg)
	}
	subscribe := `{"type":"subscribe","channel":"orders"}`
	send(t, conn, subscribe)
	if msg := receive(t, conn); msg["type"] != "subscribe_ok" {
		t.Fatalf("subscribe: %v", msg)
	}
	send(t, conn, subscribe)
	if msg := receive(t, conn); msg["code"] != "ALREADY_SUBSCRIBED" {
		t.Fatalf("second subscription: %v", msg)
	}
}

func TestStatsSnapshotOwnsItsMutableData(t *testing.T) {
	ns := NewHandler().(*Handler).space("snapshot")
	ns.stats.Connect.Ramp = []int{1}
	ns.stats.Retries = []RetryCounts{{Count: 1}}
	ns.stats.Tls.Requests = map[string]int{"1.3": 1}
	got := ns.snapshot()
	ns.stats.Connect.Ramp[0]++
	ns.stats.Retries[0].Count++
	ns.stats.Tls.Requests["1.3"]++
	ns.stats.Delays[0]++
	if got.Connect.Ramp[0] != 1 || got.Retries[0].Count != 1 || got.Tls.Requests["1.3"] != 1 || got.Delays[0] != 0 {
		t.Fatal("stats changed after the namespace lock was released")
	}
}
