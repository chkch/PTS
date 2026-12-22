// Package mockws is a loopback-only WebSocket fixture with per-namespace ground truth.
package mockws

import (
	"crypto/tls"
	"encoding/json"
	"io"
	"maps"
	"math"
	"math/rand/v2"
	"net"
	"net/http"
	"regexp"
	"slices"
	"strings"
	"sync"
	"time"

	"github.com/gorilla/websocket"
)

const (
	// CloseAuthFailed ends a connection whose login token was rejected.
	CloseAuthFailed = 4001
	// CloseServerFault ends a connection that reached the configured close_after limit.
	CloseServerFault  = 4002
	maxMessageBytes   = 4096
	maxFaultValue     = 1_000_000
	maxDelayMs        = 2000
	maxSeed           = 1<<31 - 1
	maxEventsPerOrder = 100
	// A tick faster than 10 ms would make the push rate, not the client, the bottleneck.
	minPushEveryMs = 10
	maxPushEveryMs = 60_000
	// Dead peers stop ponging long before the 20 s client heartbeat window expires.
	readWindow = 90 * time.Second
	writeWait  = 5 * time.Second
)

// Faults are deterministic per namespace; zero disables a fault.
type Faults struct {
	DropEvery      int `json:"drop_every"`
	DuplicateEvery int `json:"duplicate_every"`
	CloseAfter     int `json:"close_after"`
	ReorderEvery   int `json:"reorder_every"`
	// DelayMs is the mean delay of an ack; zero answers at once.
	DelayMs int `json:"delay_ms"`
	// DelayDist names the distribution whose mean DelayMs is; empty is a fixed delay.
	DelayDist string `json:"delay_dist"`
	// Seed selects the sample sequence of a distributed delay; zero is the default seed.
	Seed int `json:"seed"`
	// EventsPerOrder is how many events the Mock pushes for a message that carries a
	// clientOrderId; zero pushes none.
	EventsPerOrder int `json:"events_per_order"`
	// PushEveryMs is the interval between two ticks pushed to every subscribed connection;
	// zero pushes none.
	PushEveryMs int `json:"push_every_ms"`
	// ServerPingEveryMs is the interval between two Ping frames sent to every logged-in
	// connection; zero sends none.
	ServerPingEveryMs int `json:"server_ping_every_ms"`
}

// orderEvents names the events pushed for one order, in order: it is accepted, filled in
// as many partial fills as it takes, and filled.
func orderEvents(count int) []string {
	events := make([]string, 0, count)
	for i := 1; i <= count; i++ {
		switch {
		case i == 1:
			events = append(events, "accepted")
		case i == count:
			events = append(events, "filled")
		default:
			events = append(events, "partial_fill")
		}
	}
	return events
}

// delay is how long the ack of the seq-th message of a connection waits before it is
// written. A fixed delay is the same for every message. An exponential one has that
// mean and is capped at maxDelayMs; the same seed, connection and message number always
// draw the same value, whatever the order in which messages arrive.
func delay(faults Faults, connection, seq int) int {
	if faults.DelayDist == "" {
		return faults.DelayMs
	}
	source := rand.NewPCG(uint64(faults.Seed), uint64(connection)<<32|uint64(seq))
	draw := rand.New(source).Float64()
	return min(int(math.Round(-float64(faults.DelayMs)*math.Log(1-draw))), maxDelayMs)
}

type ConnectionCounts struct {
	Accepted     int `json:"accepted"`
	Closed       int `json:"closed"`
	AuthFailed   int `json:"auth_failed"`
	ServerClosed int `json:"server_closed"`
}

type MessageCounts struct {
	Received  int `json:"received"`
	Login     int `json:"login"`
	Subscribe int `json:"subscribe"`
	Client    int `json:"client"`
	Invalid   int `json:"invalid"`
}

type AckCounts struct {
	Sent       int `json:"sent"`
	Dropped    int `json:"dropped"`
	Duplicated int `json:"duplicated"`
	Reordered  int `json:"reordered"`
}

type HeartbeatCounts struct {
	ClientPings   int `json:"client_pings"`
	PongsSent     int `json:"pongs_sent"`
	ServerPings   int `json:"server_pings"`
	PongsReceived int `json:"pongs_received"`
}

// ConnectCounts is when the connections of a namespace were accepted. The seconds of the
// ramp are counted from the first connection on the Mock's own clock, so the connect rate
// can be checked without any client timestamp.
type ConnectCounts struct {
	FirstMs int64 `json:"first_ms"`
	LastMs  int64 `json:"last_ms"`
	// Ramp[i] counts the connections accepted in the i-th second after the first one.
	Ramp []int `json:"ramp"`
}

// RetryCounts is what the Mock saw between closing a connection and seeing the same client
// log in again, for one retry number. A client names itself in its login; the Mock times
// the gap on its own clock, from writing the close frame to accepting the login.
type RetryCounts struct {
	Count int   `json:"count"`
	MinMs int64 `json:"min_ms"`
	MaxMs int64 `json:"max_ms"`
}

// EventCounts is what the Mock pushed to the subscribed connections. Orders counts the
// messages that carried a clientOrderId; the other counts are events written.
type EventCounts struct {
	Orders      int `json:"orders"`
	Accepted    int `json:"accepted"`
	PartialFill int `json:"partial_fill"`
	Filled      int `json:"filled"`
	Ticks       int `json:"ticks"`
}

// Stats is the ground truth of one namespace, independent of any client's counting.
type Stats struct {
	Connections ConnectionCounts `json:"connections"`
	Messages    MessageCounts    `json:"messages"`
	Acks        AckCounts        `json:"acks"`
	Heartbeat   HeartbeatCounts  `json:"heartbeat"`
	// Delays[n] counts the messages whose ack waited n milliseconds; a duplicated ack
	// is one message.
	Delays  []int         `json:"delays"`
	Events  EventCounts   `json:"events"`
	Connect ConnectCounts `json:"connect"`
	// Retries[i] sums up the i-th retry of every named client.
	Retries []RetryCounts `json:"retries,omitempty"`
	// Tls counts the handshakes and the requests served over each TLS version; a
	// plaintext Mock leaves it empty.
	Tls TlsCounts `json:"tls"`
}

type namespace struct {
	mu            sync.Mutex
	faults        Faults
	connected     bool
	upgrading     int
	stats         Stats
	firstAccepted time.Time
	// closedAt is when the server closed each named client's connection; closes counts
	// the server closes of each named client, which tells a login which retry it completes.
	closedAt map[string]time.Time
	closes   map[string]int
}

// Handler is the loopback WebSocket fixture; its zero value is not usable, see NewHandler.
type Handler struct {
	mu       sync.Mutex
	spaces   map[string]*namespace
	upgrader websocket.Upgrader
	// fixture is set by EnableTLS; until then the Mock speaks plaintext only.
	fixtureMu sync.Mutex
	fixture   *fixtureTLS
}

// EnableTLS makes the handler serve TLS with a throwaway authority, created on the first
// call. The returned config is for the listener; AuthorityPEM is what a client trusts.
func (h *Handler) EnableTLS() (*tls.Config, error) {
	h.fixtureMu.Lock()
	defer h.fixtureMu.Unlock()
	if h.fixture == nil {
		fixture, err := newFixtureTLS()
		if err != nil {
			return nil, err
		}
		h.fixture = fixture
	}
	return h.fixture.config, nil
}

// AuthorityPEM is the certificate authority the Mock's certificate is signed with.
func (h *Handler) AuthorityPEM() []byte {
	h.fixtureMu.Lock()
	defer h.fixtureMu.Unlock()
	if h.fixture == nil {
		return nil
	}
	return slices.Clone(h.fixture.caPEM)
}

// TLSListener serves TLS on the listener with the fixture of EnableTLS, counting every
// completed handshake.
func (h *Handler) TLSListener(listener net.Listener) (net.Listener, error) {
	config, err := h.EnableTLS()
	if err != nil {
		return nil, err
	}
	h.fixtureMu.Lock()
	defer h.fixtureMu.Unlock()
	return &countingListener{Listener: listener, config: config, handshakes: &h.fixture.handshakes}, nil
}

// handshakes is how many TLS handshakes the Mock completed, on any namespace.
func (h *Handler) handshakes() int64 {
	h.fixtureMu.Lock()
	defer h.fixtureMu.Unlock()
	if h.fixture == nil {
		return 0
	}
	return h.fixture.handshakes.Load()
}

var namespacePattern = regexp.MustCompile(`^[a-z0-9-]{1,64}$`)

func NewHandler() http.Handler {
	// Gorilla's default accepts non-browser clients and checks the Host for browser origins.
	return &Handler{spaces: make(map[string]*namespace), upgrader: websocket.Upgrader{
		HandshakeTimeout: writeWait,
	}}
}

func (h *Handler) space(name string) *namespace {
	h.mu.Lock()
	defer h.mu.Unlock()
	if space, ok := h.spaces[name]; ok {
		return space
	}
	space := &namespace{
		stats:    Stats{Delays: make([]int, maxDelayMs+1)},
		closedAt: make(map[string]time.Time),
		closes:   make(map[string]int),
	}
	h.spaces[name] = space
	return space
}

func writeJSON(w http.ResponseWriter, status int, value any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	json.NewEncoder(w).Encode(value)
}

func (h *Handler) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	if r.URL.Path == "/health" && r.Method == http.MethodGet {
		writeJSON(w, 200, map[string]bool{"ready": true})
		return
	}
	name := r.URL.Query().Get("namespace")
	if !namespacePattern.MatchString(name) {
		http.Error(w, "INVALID_NAMESPACE", 400)
		return
	}
	space := h.space(name)
	// Every request is counted under the TLS version it arrived over, when it did.
	if r.TLS != nil {
		version := strings.TrimPrefix(tls.VersionName(r.TLS.Version), "TLS ")
		space.count(func(s *Stats) {
			if s.Tls.Requests == nil {
				s.Tls.Requests = make(map[string]int)
			}
			s.Tls.Requests[version]++
		})
	}
	switch {
	case r.URL.Path == "/__admin/stats" && r.Method == http.MethodGet:
		stats := space.snapshot()
		stats.Tls.Handshakes = int(h.handshakes())
		writeJSON(w, 200, stats)
	case r.URL.Path == "/__admin/config" && r.Method == http.MethodPost:
		h.configure(w, r, space)
	case r.URL.Path == "/v1/ws" && r.Method == http.MethodGet:
		// Upgrade writes the 101 before returning. Reserve the configuration first
		// without serializing simultaneous handshakes on a potentially slow socket.
		space.mu.Lock()
		space.upgrading++
		space.mu.Unlock()
		conn, err := h.upgrader.Upgrade(w, r, nil)
		space.mu.Lock()
		space.upgrading--
		space.connected = space.connected || err == nil
		space.mu.Unlock()
		if err != nil {
			return
		}
		space.serve(conn, r.TLS != nil)
	default:
		http.NotFound(w, r)
	}
}

func (h *Handler) configure(w http.ResponseWriter, r *http.Request, space *namespace) {
	var faults *Faults
	decoder := json.NewDecoder(http.MaxBytesReader(w, r.Body, 2048))
	decoder.DisallowUnknownFields()
	if decoder.Decode(&faults) != nil || faults == nil || decoder.Decode(new(any)) != io.EOF {
		http.Error(w, "INVALID_FAULTS", 400)
		return
	}
	for _, value := range []int{faults.DropEvery, faults.DuplicateEvery, faults.CloseAfter, faults.ReorderEvery} {
		if value < 0 || value > maxFaultValue {
			http.Error(w, "INVALID_FAULTS", 400)
			return
		}
	}
	if faults.DelayMs < 0 || faults.DelayMs > maxDelayMs || faults.Seed < 0 || faults.Seed > maxSeed ||
		(faults.DelayDist != "" && (faults.DelayDist != "exponential" || faults.DelayMs == 0)) ||
		faults.EventsPerOrder < 0 || faults.EventsPerOrder > maxEventsPerOrder ||
		(faults.PushEveryMs != 0 &&
			(faults.PushEveryMs < minPushEveryMs || faults.PushEveryMs > maxPushEveryMs)) ||
		(faults.ServerPingEveryMs != 0 &&
			(faults.ServerPingEveryMs < minPushEveryMs || faults.ServerPingEveryMs > maxPushEveryMs)) {
		http.Error(w, "INVALID_FAULTS", 400)
		return
	}
	space.mu.Lock()
	locked := space.connected || space.upgrading > 0
	if !locked {
		space.faults = *faults
	}
	space.mu.Unlock()
	if locked {
		http.Error(w, "CONFIG_LOCKED", 409)
		return
	}
	writeJSON(w, 200, map[string]bool{"ready": true})
}

// hold decides whether the ack of the seq-th message waits for the next message of its
// connection and is sent after it, out of order. A dropped ack has nothing to reorder and
// a duplicated one would arrive twice late, so neither is held.
func hold(seq int, faults Faults) bool {
	every := func(n int) bool { return n > 0 && seq%n == 0 }
	return every(faults.ReorderEvery) && !every(faults.DropEvery) && !every(faults.DuplicateEvery)
}

// pause waits out a delay before an ack is written.
func pause(ms int) {
	if ms > 0 {
		time.Sleep(time.Duration(ms) * time.Millisecond)
	}
}

func (n *namespace) count(update func(*Stats)) {
	n.mu.Lock()
	update(&n.stats)
	n.mu.Unlock()
}

func (n *namespace) snapshot() Stats {
	n.mu.Lock()
	defer n.mu.Unlock()
	stats := n.stats
	stats.Delays = slices.Clone(stats.Delays)
	stats.Connect.Ramp = slices.Clone(stats.Connect.Ramp)
	stats.Retries = slices.Clone(stats.Retries)
	stats.Tls.Requests = maps.Clone(stats.Tls.Requests)
	return stats
}

// recordRetry uses the login frame's arrival time. Neither time waiting for
// the stats lock nor time writing login_ok belongs to the reconnect interval.
func (n *namespace) recordRetry(client string, receivedAt time.Time) {
	n.mu.Lock()
	defer n.mu.Unlock()
	closedAt, closed := n.closedAt[client]
	if !closed || receivedAt.Before(closedAt) {
		return
	}
	delete(n.closedAt, client)
	gap := receivedAt.Sub(closedAt).Milliseconds()
	index := n.closes[client] - 1
	for len(n.stats.Retries) <= index {
		n.stats.Retries = append(n.stats.Retries, RetryCounts{MinMs: math.MaxInt64})
	}
	retry := &n.stats.Retries[index]
	retry.Count++
	retry.MinMs, retry.MaxMs = min(retry.MinMs, gap), max(retry.MaxMs, gap)
}

func (n *namespace) serve(conn *websocket.Conn, secure bool) {
	n.mu.Lock()
	n.stats.Connections.Accepted++
	if secure {
		n.stats.Tls.BusinessRequests++
	}
	// The connection number varies the delays of connections that send the same sequences.
	connection := n.stats.Connections.Accepted
	accepted := time.Now()
	connect := &n.stats.Connect
	if connect.FirstMs == 0 {
		n.firstAccepted = accepted
		connect.FirstMs = accepted.UnixMilli()
	}
	connect.LastMs = accepted.UnixMilli()
	second := int(accepted.Sub(n.firstAccepted) / time.Second)
	for len(connect.Ramp) <= second {
		connect.Ramp = append(connect.Ramp, 0)
	}
	connect.Ramp[second]++
	// Faults are frozen once this connection exists, so one read serves the whole session.
	faults := n.faults
	n.mu.Unlock()
	// Sequence numbers are per connection: they let one client detect its own gaps.
	seq := 0
	// Closed is counted exactly once, and before any close frame the server sends.
	var once sync.Once
	closed := func() { once.Do(func() { n.count(func(s *Stats) { s.Connections.Closed++ }) }) }
	defer closed()
	defer conn.Close()
	// The tick and heartbeat goroutines of this connection stop before it closes.
	done := make(chan struct{})
	var workers sync.WaitGroup
	stopWorkers := sync.OnceFunc(func() {
		close(done)
		workers.Wait()
	})
	defer stopWorkers()
	conn.SetReadLimit(maxMessageBytes)
	conn.SetReadDeadline(time.Now().Add(readWindow))
	conn.SetPongHandler(func(string) error {
		n.count(func(s *Stats) { s.Heartbeat.PongsReceived++ })
		conn.SetReadDeadline(time.Now().Add(readWindow))
		return nil
	})
	conn.SetPingHandler(func(data string) error {
		n.count(func(s *Stats) { s.Heartbeat.ClientPings++ })
		conn.SetReadDeadline(time.Now().Add(readWindow))
		if err := conn.WriteControl(websocket.PongMessage, []byte(data), time.Now().Add(writeWait)); err != nil {
			return err
		}
		n.count(func(s *Stats) { s.Heartbeat.PongsSent++ })
		return nil
	})
	var write sync.Mutex
	send := func(value any) bool {
		write.Lock()
		defer write.Unlock()
		conn.SetWriteDeadline(time.Now().Add(writeWait))
		return conn.WriteJSON(value) == nil
	}
	// The name a client sends with its login ties its reconnects to the closes it suffered.
	client := ""
	closeWith := func(code int, reason string) {
		stopWorkers()
		if code == CloseServerFault {
			n.count(func(s *Stats) {
				s.Connections.ServerClosed++
				if client != "" {
					n.closedAt[client] = time.Now()
					n.closes[client]++
				}
			})
		}
		closed()
		conn.WriteControl(websocket.CloseMessage,
			websocket.FormatCloseMessage(code, reason), time.Now().Add(writeWait))
	}
	fail := func(code string) { send(map[string]string{"type": "error", "code": code}) }
	// Every pushed event carries a per-connection number, so a client can detect a gap.
	// The read loop and the tick goroutine both push, so the number is assigned under the
	// write lock, together with the write.
	eseq := 0
	pushEvent := func(value map[string]any) bool {
		write.Lock()
		defer write.Unlock()
		eseq++
		value["type"], value["channel"], value["eseq"] = "event", "orders", eseq
		conn.SetWriteDeadline(time.Now().Add(writeWait))
		return conn.WriteJSON(value) == nil
	}
	// Count only frames written. A duplicate shares the first copy's sampled delay.
	sendAck := func(sequence, id int, reordered bool) bool {
		if faults.DropEvery > 0 && sequence%faults.DropEvery == 0 {
			n.count(func(s *Stats) { s.Acks.Dropped++ })
			return true
		}
		wait := delay(faults, connection, sequence)
		pause(wait)
		ack := map[string]any{"type": "ack", "seq": sequence, "n": id}
		if !send(ack) {
			return false
		}
		n.count(func(s *Stats) {
			s.Acks.Sent++
			if reordered {
				s.Acks.Reordered++
			}
			if faults.DelayMs > 0 {
				s.Delays[wait]++
			}
		})
		if faults.DuplicateEvery > 0 && sequence%faults.DuplicateEvery == 0 {
			if !send(ack) {
				return false
			}
			n.count(func(s *Stats) { s.Acks.Sent++; s.Acks.Duplicated++ })
		}
		return true
	}
	loggedIn, subscribed := false, false
	received := 0
	// An ack held for the reorder fault until the next message of this connection.
	type heldAck struct{ seq, n int }
	var held *heldAck
	// An ack still held when the connection ends never reaches the client.
	defer func() {
		if held != nil {
			n.count(func(s *Stats) { s.Acks.Dropped++ })
		}
	}()
	for {
		_, data, err := conn.ReadMessage()
		if err != nil {
			return
		}
		receivedAt := time.Now()
		var in struct {
			Type          string `json:"type"`
			Token         string `json:"token"`
			Channel       string `json:"channel"`
			N             int    `json:"n"`
			ClientOrderID string `json:"clientOrderId"`
			Client        string `json:"client"`
		}
		if json.Unmarshal(data, &in) != nil || in.Type == "" {
			n.count(func(s *Stats) { s.Messages.Invalid++ })
			fail("BAD_MESSAGE")
			continue
		}
		n.count(func(s *Stats) { s.Messages.Received++ })
		switch in.Type {
		case "login":
			if loggedIn {
				fail("ALREADY_LOGGED_IN")
				continue
			}
			n.count(func(s *Stats) { s.Messages.Login++ })
			if in.Token != "fixture-token" {
				n.count(func(s *Stats) { s.Connections.AuthFailed++ })
				fail("AUTH_FAILED")
				closeWith(CloseAuthFailed, "AUTH_FAILED")
				return
			}
			loggedIn = true
			client = in.Client
			if client != "" {
				n.recordRetry(client, receivedAt)
			}
			if !send(map[string]string{"type": "login_ok"}) {
				return
			}
			if faults.ServerPingEveryMs > 0 {
				workers.Go(func() {
					ticker := time.NewTicker(time.Duration(faults.ServerPingEveryMs) * time.Millisecond)
					defer ticker.Stop()
					for {
						select {
						case <-done:
							return
						case <-ticker.C:
							if err := conn.WriteControl(websocket.PingMessage, []byte("hb"), time.Now().Add(writeWait)); err != nil {
								return
							}
							n.count(func(s *Stats) { s.Heartbeat.ServerPings++ })
						}
					}
				})
			}
		case "subscribe":
			if !loggedIn {
				fail("NOT_LOGGED_IN")
				continue
			}
			if in.Channel != "orders" {
				fail("UNKNOWN_CHANNEL")
				continue
			}
			if subscribed {
				fail("ALREADY_SUBSCRIBED")
				continue
			}
			subscribed = true
			n.count(func(s *Stats) { s.Messages.Subscribe++ })
			if !send(map[string]string{"type": "subscribe_ok", "channel": in.Channel}) {
				return
			}
			if faults.PushEveryMs > 0 {
				workers.Go(func() {
					ticker := time.NewTicker(time.Duration(faults.PushEveryMs) * time.Millisecond)
					defer ticker.Stop()
					for {
						select {
						case <-done:
							return
						case <-ticker.C:
							if !pushEvent(map[string]any{"event": "tick"}) {
								return
							}
							n.count(func(s *Stats) { s.Events.Ticks++ })
						}
					}
				})
			}
		case "msg":
			if !loggedIn {
				fail("NOT_LOGGED_IN")
				continue
			}
			n.count(func(s *Stats) { s.Messages.Client++ })
			received++
			seq++
			if held == nil && hold(seq, faults) {
				held = &heldAck{seq, in.N}
			} else {
				if !sendAck(seq, in.N, false) {
					return
				}
				if held != nil {
					if !sendAck(held.seq, held.n, true) {
						return
					}
					held = nil
				}
			}
			// The events of an order follow the decision on its ack: they are pushed even
			// when the ack was dropped or is held back for the reorder fault.
			if in.ClientOrderID != "" {
				n.count(func(s *Stats) { s.Events.Orders++ })
				for _, kind := range orderEvents(faults.EventsPerOrder) {
					if !pushEvent(map[string]any{"event": kind, "clientOrderId": in.ClientOrderID}) {
						return
					}
					n.count(func(s *Stats) {
						switch kind {
						case "accepted":
							s.Events.Accepted++
						case "filled":
							s.Events.Filled++
						default:
							s.Events.PartialFill++
						}
					})
				}
			}
			if limit := faults.CloseAfter; limit > 0 && received >= limit {
				closeWith(CloseServerFault, "SERVER_FAULT")
				return
			}
		default:
			n.count(func(s *Stats) { s.Messages.Invalid++ })
			fail("UNKNOWN_TYPE")
		}
	}
}
