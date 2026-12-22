package mockhttp

import (
	"crypto/hmac"
	cryptorand "crypto/rand"
	"crypto/sha256"
	"crypto/tls"
	"encoding/base64"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"maps"
	"math"
	"math/rand/v2"
	"net"
	"net/http"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"sync"
	"time"
)

const (
	maxFaultValue = 1_000_000
	maxDelayMs    = 2000
	maxSeed       = 1<<31 - 1
	// A timed-out request is never answered; the handler only outlives the client's patience.
	holdTimeout = 10 * time.Second
)

// Faults are deterministic per namespace; zero disables a fault.
type Faults struct {
	ErrorEvery     int `json:"error_every"`
	ErrorStatus    int `json:"error_status"`
	LimitPerSecond int `json:"limit_per_second"`
	TimeoutEvery   int `json:"timeout_every"`
	CloseEvery     int `json:"close_every"`
	DelayMs        int `json:"delay_ms"`
	// DelayDist names the distribution of the delay whose mean is DelayMs; empty is fixed.
	DelayDist string `json:"delay_dist"`
	// Seed selects the sample sequence of a distributed delay; zero is the default seed.
	Seed int `json:"seed"`
	// BizErrorEvery makes every n-th order attempt fail with a business code in an HTTP 200.
	BizErrorEvery int `json:"biz_error_every"`
	// BizErrorRateBp is the chance in basis points that an order attempt fails with a
	// business code, drawn per attempt from the seed; zero turns the chance off.
	BizErrorRateBp int `json:"biz_error_rate_bp"`
	// AuthMode is how the chain authenticates after the login: an opaque bearer token, a
	// JWT the Mock signs, or an API key in the X-API-Key header.
	AuthMode string `json:"auth_mode"`
	// AuthFaultEvery makes every n-th login issue a credential the Mock then rejects: an
	// expired JWT or a revoked API key.
	AuthFaultEvery int `json:"auth_fault_every"`
	// WatchHeaders names up to eight request headers whose presence is counted per step
	// of the chain, so a client's header inheritance can be checked.
	WatchHeaders []string `json:"watch_headers"`
}

var headerName = regexp.MustCompile(`^[!#$%&'*+.^_` + "`" + `|~0-9A-Za-z-]+$`)

var jwtSecret = []byte("fixture-jwt-secret")

// jwt is an HS256 token signed with the fixture secret. The Mock is the only party that
// signs or verifies, so the secret is public and fixed.
func jwt(subject, id string, issued, expires int64) string {
	encode := base64.RawURLEncoding.EncodeToString
	header := encode([]byte(`{"alg":"HS256","typ":"JWT"}`))
	payload := encode([]byte(fmt.Sprintf(`{"sub":%q,"jti":%q,"iat":%d,"exp":%d}`, subject, id, issued, expires)))
	mac := hmac.New(sha256.New, jwtSecret)
	mac.Write([]byte(header + "." + payload))
	return header + "." + payload + "." + encode(mac.Sum(nil))
}

// validJWT tells whether a token is one the Mock signed and whose expiry is still ahead.
func validJWT(token string, now int64) bool {
	parts := strings.Split(token, ".")
	if len(parts) != 3 {
		return false
	}
	mac := hmac.New(sha256.New, jwtSecret)
	mac.Write([]byte(parts[0] + "." + parts[1]))
	if !hmac.Equal([]byte(parts[2]), []byte(base64.RawURLEncoding.EncodeToString(mac.Sum(nil)))) {
		return false
	}
	payload, err := base64.RawURLEncoding.DecodeString(parts[1])
	var claims struct {
		Exp int64 `json:"exp"`
	}
	return err == nil && json.Unmarshal(payload, &claims) == nil && claims.Exp > now
}

// credential is what a successful login hands out, and whether the Mock will accept it.
func (s *space) credential(now int64) (token string, accepted bool) {
	s.logins++
	random := make([]byte, 16)
	if _, err := cryptorand.Read(random); err != nil {
		return "", false
	}
	token = hex.EncodeToString(random)
	mode := s.faults.AuthMode
	faulty := (mode == "apikey" || mode == "jwt") && s.faults.AuthFaultEvery > 0 && s.logins%s.faults.AuthFaultEvery == 0
	if mode == "jwt" {
		// A distinct jti keeps logins made in the same second isolated by namespace.
		if faulty {
			return jwt("alice", token, now-660, now-60), false
		}
		token = jwt("alice", token, now, now+600)
	}
	if !faulty {
		s.tokens[token] = true
	}
	return token, !faulty
}

// failsByChance draws an order attempt's business failure from the seeded rate: the same
// seed and attempt number always give the same answer, whatever the order of arrival.
func (s *space) failsByChance(attempt int) bool {
	if s.faults.BizErrorRateBp == 0 {
		return false
	}
	draw := rand.New(rand.NewPCG(uint64(s.faults.Seed), uint64(attempt))).Float64()
	return draw < float64(s.faults.BizErrorRateBp)/10_000
}

// authorized tells whether a request after the login carries a credential the Mock accepts
// in the configured auth mode; a credential of another mode is never accepted.
func (s *space) authorized(r *http.Request, now int64) bool {
	auth, keys := r.Header.Values("Authorization"), r.Header.Values("X-API-Key")
	if s.faults.AuthMode == "apikey" {
		return len(auth) == 0 && len(keys) == 1 && s.tokens[keys[0]]
	}
	if len(keys) != 0 || len(auth) != 1 {
		return false
	}
	scheme, token, ok := strings.Cut(auth[0], " ")
	return ok && strings.EqualFold(scheme, "Bearer") && s.tokens[token] &&
		(s.faults.AuthMode != "jwt" || validJWT(token, now))
}

// delay is how long the seq-th echo request of a namespace waits before its answer.
// A fixed delay is the same for every request. An exponential one has that mean and is
// capped at maxDelayMs; the same seed and request number always draw the same value,
// whatever the order in which concurrent requests arrive.
func delay(faults Faults, seq int) int {
	if faults.DelayDist == "" {
		return faults.DelayMs
	}
	unit := rand.New(rand.NewPCG(uint64(faults.Seed), uint64(seq))).Float64()
	return min(int(math.Round(-float64(faults.DelayMs)*math.Log(1-unit))), maxDelayMs)
}

// ChainSteps counts the requests of the four steps of the order chain.
type ChainSteps struct {
	Login  int `json:"login"`
	Order  int `json:"order"`
	Query  int `json:"query"`
	Cancel int `json:"cancel"`
}

func (steps *ChainSteps) at(step string) *int {
	switch step {
	case "login":
		return &steps.Login
	case "order":
		return &steps.Order
	case "query":
		return &steps.Query
	default:
		return &steps.Cancel
	}
}

// ChainCounts is the ground truth of the order chain. Received counts every request of a
// step and Answered those answered with HTTP 200 and business code 0. The other counts
// are the other outcomes: wrong credentials, a missing or unknown token, an unknown order,
// the business error fault and a second cancel of the same order.
type ChainCounts struct {
	Received         ChainSteps `json:"received"`
	Answered         ChainSteps `json:"answered"`
	BadCredentials   int        `json:"bad_credentials"`
	Unauthorized     int        `json:"unauthorized"`
	NotFound         int        `json:"not_found"`
	BizError         int        `json:"biz_error"`
	AlreadyCancelled int        `json:"already_cancelled"`
	// AuthFault counts the logins that issued a credential the Mock rejects afterwards.
	AuthFault int `json:"auth_fault"`
	// Headers[step][name] counts the requests of a step that carried a watched header.
	Headers map[string]map[string]int `json:"headers,omitempty"`
}

// FaultCounts is what the Mock did to the echo requests it received, by kind.
type FaultCounts struct {
	Error       int `json:"error"`
	RateLimited int `json:"rate_limited"`
	Timeout     int `json:"timeout"`
	Closed      int `json:"closed"`
}

// Counts is the ground truth of one namespace, independent of any client's counting.
// Received counts every business request whose body was read; Completed grows when its
// handler ends, answered or not. Statuses counts the answers by HTTP status code.
type Counts struct {
	Received  int            `json:"received"`
	Completed int            `json:"completed"`
	Failed    int            `json:"failed"`
	Statuses  map[string]int `json:"statuses"`
	Faults    FaultCounts    `json:"faults"`
	// Delays[n] counts the echo answers that waited n milliseconds of configured delay.
	Delays []int       `json:"delays"`
	Chain  ChainCounts `json:"chain"`
	// Tls counts the handshakes and the requests served over each TLS version; a
	// plaintext Mock leaves it empty.
	Tls TlsCounts `json:"tls"`
}

type Verification struct {
	Received   int `json:"received"`
	Matched    int `json:"matched"`
	Mismatched int `json:"mismatched"`
}

// The fault a request is answered with; the order is also the precedence.
const (
	answered = iota
	faultError
	faultLimited
	faultTimeout
	faultClosed
)

type space struct {
	mu     sync.Mutex
	faults Faults
	// seq numbers the echo requests of one namespace; the every-N faults read it.
	seq int
	// served is the number of echo requests answered in the current rate-limit second.
	second int64
	served int
	counts Counts
	// The order chain: the tokens login issued, the orders by id with their cancel state,
	// and the order attempts, which the business error fault counts on.
	tokens   map[string]bool
	orders   map[string]bool
	attempts int
	created  int
	logins   int
}

func (s *space) count(update func(*Counts)) {
	s.mu.Lock()
	update(&s.counts)
	s.mu.Unlock()
}

// The response is encoded after unlocking. No mutable map or slice can remain shared.
func (s *space) snapshot() Counts {
	s.mu.Lock()
	defer s.mu.Unlock()
	counts := s.counts
	counts.Statuses = maps.Clone(counts.Statuses)
	counts.Delays = slices.Clone(counts.Delays)
	counts.Tls.Requests = maps.Clone(counts.Tls.Requests)
	counts.Chain.Headers = maps.Clone(counts.Chain.Headers)
	for step, headers := range counts.Chain.Headers {
		counts.Chain.Headers[step] = maps.Clone(headers)
	}
	return counts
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

// plan decides what the client must observe for the next echo request of one namespace.
// A close wins over a timeout, a timeout over the rate limit and the rate limit over the
// error status. The configured delay replaces the request's own delay for every answer.
func (s *space) plan(echo bool, own int) (fault, wait, status int) {
	s.mu.Lock()
	defer s.mu.Unlock()
	faults, wait := s.faults, own
	if !echo {
		return answered, wait, 0
	}
	s.seq++
	every := func(n int) bool { return n > 0 && s.seq%n == 0 }
	switch {
	case every(faults.CloseEvery):
		fault = faultClosed
		s.counts.Faults.Closed++
	case every(faults.TimeoutEvery):
		fault = faultTimeout
		s.counts.Faults.Timeout++
	case faults.LimitPerSecond > 0 && !s.admit(faults.LimitPerSecond):
		fault = faultLimited
		s.counts.Faults.RateLimited++
	case every(faults.ErrorEvery):
		fault = faultError
		status = faults.ErrorStatus
		s.counts.Faults.Error++
	}
	if faults.DelayMs > 0 {
		wait = delay(faults, s.seq)
	}
	return fault, wait, status
}

// admit consumes one request of the per-second allowance; false means the limit is reached.
func (s *space) admit(allowance int) bool {
	second := now().Unix()
	if second != s.second {
		s.second, s.served = second, 0
	}
	if s.served >= allowance {
		return false
	}
	s.served++
	return true
}

// respond counts the answer before writing it, so the truth never depends on the write.
func respond(s *space, w http.ResponseWriter, status int, body string) {
	s.count(func(c *Counts) {
		c.Statuses[strconv.Itoa(status)]++
		if status >= 400 {
			c.Failed++
		}
	})
	w.WriteHeader(status)
	io.WriteString(w, body)
}

// closeWithoutAnswer ends the connection before any status line reaches the client.
func closeWithoutAnswer(w http.ResponseWriter) {
	if hijacker, ok := w.(http.Hijacker); ok {
		if conn, _, err := hijacker.Hijack(); err == nil {
			conn.Close()
		}
	}
}

// hold waits for the client to give up on a request that will not be answered.
func hold(r *http.Request) {
	timer := time.NewTimer(holdTimeout)
	defer timer.Stop()
	select {
	case <-r.Context().Done():
	case <-timer.C:
	}
}

// Handler is the loopback HTTP fixture; its zero value is not usable, see NewHandler.
type Handler struct {
	mu       sync.Mutex
	spaces   map[string]*space
	expected map[string][]string
	verified map[string]Verification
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

var namespacePattern = regexp.MustCompile(`^[a-z0-9-]{1,64}$`)

var (
	orderPath  = regexp.MustCompile(`^/v1/orders/(o-[0-9]{1,9})$`)
	cancelPath = regexp.MustCompile(`^/v1/orders/(o-[0-9]{1,9})/cancel$`)
)

// chainRoute tells whether a request is a step of the order chain, and which one.
func chainRoute(method, path string) (step, order string, chained bool) {
	switch {
	case path == "/v1/login" && method == http.MethodPost:
		return "login", "", true
	case path == "/v1/orders" && method == http.MethodPost:
		return "order", "", true
	}
	if match := orderPath.FindStringSubmatch(path); match != nil && method == http.MethodGet {
		return "query", match[1], true
	}
	if match := cancelPath.FindStringSubmatch(path); match != nil && method == http.MethodPost {
		return "cancel", match[1], true
	}
	return "", "", false
}

// decide is the Mock's answer to one request of the order chain, and counts it. A
// business failure is an HTTP 200 whose body carries a non-zero code.
func (s *space) decide(step, order string, r *http.Request, body []byte) (int, string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	c := &s.counts.Chain
	*c.Received.at(step)++
	if len(s.faults.WatchHeaders) > 0 {
		if c.Headers == nil {
			c.Headers = make(map[string]map[string]int)
		}
		counts := c.Headers[step]
		if counts == nil {
			counts = make(map[string]int, len(s.faults.WatchHeaders))
			for _, name := range s.faults.WatchHeaders {
				counts[name] = 0
			}
			c.Headers[step] = counts
		}
		for name := range counts {
			if len(r.Header.Values(name)) > 0 {
				counts[name]++
			}
		}
	}
	if step == "login" {
		var in struct {
			Password string `json:"password"`
		}
		if json.Unmarshal(body, &in) != nil || in.Password != "fixture-password" {
			c.BadCredentials++
			return 401, `{"ok":false,"code":401001,"message":"BAD_CREDENTIALS"}`
		}
		now := time.Now().Unix()
		token, accepted := s.credential(now)
		if !accepted {
			c.AuthFault++
		}
		c.Answered.Login++
		return 200, `{"ok":true,"code":0,"data":{"token":"` + token + `"}}`
	}
	if !s.authorized(r, time.Now().Unix()) {
		c.Unauthorized++
		return 401, `{"ok":false,"code":401002,"message":"UNAUTHORIZED"}`
	}
	switch step {
	case "order":
		s.attempts++
		if every := s.faults.BizErrorEvery; (every > 0 && s.attempts%every == 0) || s.failsByChance(s.attempts) {
			c.BizError++
			return 200, `{"ok":false,"code":1001,"message":"INSUFFICIENT_BALANCE"}`
		}
		s.created++
		id := fmt.Sprintf("o-%d", s.created)
		s.orders[id] = false
		c.Answered.Order++
		return 200, `{"ok":true,"code":0,"data":{"orderId":"` + id + `"}}`
	case "query":
		cancelled, known := s.orders[order]
		if !known {
			c.NotFound++
			return 404, `{"ok":false,"code":404001,"message":"ORDER_NOT_FOUND"}`
		}
		c.Answered.Query++
		state := "NEW"
		if cancelled {
			state = "CANCELLED"
		}
		return 200, `{"ok":true,"code":0,"data":{"orderId":"` + order + `","status":"` + state + `"}}`
	default:
		cancelled, known := s.orders[order]
		if !known {
			c.NotFound++
			return 404, `{"ok":false,"code":404001,"message":"ORDER_NOT_FOUND"}`
		}
		if cancelled {
			c.AlreadyCancelled++
			return 200, `{"ok":false,"code":409001,"message":"ALREADY_CANCELLED"}`
		}
		s.orders[order] = true
		c.Answered.Cancel++
		return 200, `{"ok":true,"code":0,"data":{"orderId":"` + order + `","status":"CANCELLED"}}`
	}
}

// now is the rate limiter's clock; tests pin it so a window edge cannot fall inside a case.
var now = time.Now

func NewHandler() http.Handler {
	return &Handler{spaces: make(map[string]*space),
		expected: make(map[string][]string), verified: make(map[string]Verification)}
}

func (h *Handler) space(name string) *space {
	h.mu.Lock()
	defer h.mu.Unlock()
	if s, ok := h.spaces[name]; ok {
		return s
	}
	s := &space{
		counts: Counts{Statuses: make(map[string]int), Delays: make([]int, maxDelayMs+1)},
		tokens: make(map[string]bool), orders: make(map[string]bool),
	}
	h.spaces[name] = s
	return s
}

// Length framing keeps the digest unambiguous; values are never logged or returned.
func requestDigest(method, uri string, header http.Header, body []byte) string {
	hash := sha256.New()
	part := func(value []byte) {
		var length [8]byte
		binary.BigEndian.PutUint64(length[:], uint64(len(value)))
		hash.Write(length[:])
		hash.Write(value)
	}
	part([]byte(method))
	part([]byte(uri))
	for _, name := range []string{"authorization", "content-type", "x-fixture-signature"} {
		part([]byte(name))
		part([]byte(header.Get(name)))
	}
	part(body)
	return hex.EncodeToString(hash.Sum(nil))
}

func fixtureSignatureValid(r *http.Request, body []byte) bool {
	provided := r.Header.Get("X-Fixture-Signature")
	if provided == "" {
		return true
	}
	mac := hmac.New(sha256.New, []byte("fixture-key"))
	mac.Write([]byte(r.Method))
	scheme := "http://"
	if r.TLS != nil {
		scheme = "https://"
	}
	mac.Write([]byte(scheme + r.Host + r.URL.RequestURI()))
	mac.Write(body)
	mac.Write([]byte(r.Header.Get("Authorization")))
	want := hex.EncodeToString(mac.Sum(nil))
	return hmac.Equal([]byte(provided), []byte(want))
}

// configure freezes the faults of a namespace before its first request.
func (h *Handler) configure(w http.ResponseWriter, r *http.Request, s *space) {
	var faults *Faults
	decoder := json.NewDecoder(http.MaxBytesReader(w, r.Body, 2048))
	decoder.DisallowUnknownFields()
	if decoder.Decode(&faults) != nil || faults == nil || decoder.Decode(new(any)) != io.EOF {
		http.Error(w, "INVALID_FAULTS", 400)
		return
	}
	bounded := faults.DelayMs >= 0 && faults.DelayMs <= maxDelayMs &&
		(faults.ErrorStatus == 0 || faults.ErrorStatus >= 400 && faults.ErrorStatus <= 599) &&
		faults.Seed >= 0 && faults.Seed <= maxSeed &&
		(faults.DelayDist == "" || faults.DelayDist == "exponential" && faults.DelayMs > 0)
	bounded = bounded && (faults.AuthMode == "" || faults.AuthMode == "bearer" ||
		faults.AuthMode == "jwt" || faults.AuthMode == "apikey") && len(faults.WatchHeaders) <= 8 &&
		faults.BizErrorRateBp >= 0 && faults.BizErrorRateBp <= 10_000 &&
		(faults.AuthFaultEvery == 0 || faults.AuthMode == "jwt" || faults.AuthMode == "apikey")
	watched := make(map[string]bool, len(faults.WatchHeaders))
	for index, name := range faults.WatchHeaders {
		bounded = bounded && headerName.MatchString(name) && !watched[http.CanonicalHeaderKey(name)]
		watched[http.CanonicalHeaderKey(name)] = true
		faults.WatchHeaders[index] = http.CanonicalHeaderKey(name)
	}
	for _, value := range []int{faults.ErrorEvery, faults.LimitPerSecond, faults.TimeoutEvery, faults.CloseEvery, faults.BizErrorEvery, faults.AuthFaultEvery} {
		bounded = bounded && value >= 0 && value <= maxFaultValue
	}
	if !bounded {
		http.Error(w, "INVALID_FAULTS", 400)
		return
	}
	// An error fault without a status is a 500, like the /v1/fail fixture.
	if faults.ErrorStatus == 0 {
		faults.ErrorStatus = http.StatusInternalServerError
	}
	s.mu.Lock()
	locked := s.counts.Received > 0
	if !locked {
		s.faults = *faults
	}
	s.mu.Unlock()
	if locked {
		http.Error(w, "CONFIG_LOCKED", 409)
		return
	}
	io.WriteString(w, `{"ready":true}`)
}

func (h *Handler) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Content-Type", "application/json")
	if r.URL.Path == "/health" && r.Method == http.MethodGet {
		io.WriteString(w, `{"ready":true}`)
		return
	}
	namespace := r.URL.Query().Get("namespace")
	if !namespacePattern.MatchString(namespace) {
		http.Error(w, "INVALID_NAMESPACE", 400)
		return
	}
	s := h.space(namespace)
	// Every request is counted under the TLS version it arrived over, when it did.
	if r.TLS != nil {
		version := strings.TrimPrefix(tls.VersionName(r.TLS.Version), "TLS ")
		s.count(func(s *Counts) {
			if s.Tls.Requests == nil {
				s.Tls.Requests = make(map[string]int)
			}
			s.Tls.Requests[version]++
		})
	}
	if r.URL.Path == "/__admin/stats" && r.Method == http.MethodGet {
		counts := s.snapshot()
		counts.Tls.Handshakes = int(h.handshakes())
		json.NewEncoder(w).Encode(counts)
		return
	}
	if r.URL.Path == "/__admin/config" && r.Method == http.MethodPost {
		h.configure(w, r, s)
		return
	}
	if r.URL.Path == "/__admin/verification" && r.Method == http.MethodGet {
		h.mu.Lock()
		verification := h.verified[namespace]
		h.mu.Unlock()
		json.NewEncoder(w).Encode(verification)
		return
	}
	if r.URL.Path == "/__admin/expect" && r.Method == http.MethodPost {
		var input struct {
			Digests []string `json:"digests"`
		}
		decoder := json.NewDecoder(http.MaxBytesReader(w, r.Body, 2048))
		decoder.DisallowUnknownFields()
		if err := decoder.Decode(&input); err != nil || decoder.Decode(new(any)) != io.EOF || len(input.Digests) == 0 || len(input.Digests) > 20 {
			http.Error(w, "INVALID_EXPECTATION", 400)
			return
		}
		for _, digest := range input.Digests {
			if len(digest) != 64 || strings.Trim(digest, "0123456789abcdef") != "" {
				http.Error(w, "INVALID_EXPECTATION", 400)
				return
			}
		}
		h.mu.Lock()
		_, exists := h.expected[namespace]
		if !exists {
			h.expected[namespace] = input.Digests
		}
		h.mu.Unlock()
		if exists {
			http.Error(w, "ALREADY_REGISTERED", 409)
			return
		}
		io.WriteString(w, `{"ready":true}`)
		return
	}
	verify := r.URL.Path == "/v1/verify" || strings.HasPrefix(r.URL.Path, "/v1/verify/")
	echo := r.URL.Path == "/v1/echo"
	step, order, chained := chainRoute(r.Method, r.URL.Path)
	if !verify && !echo && !chained && r.URL.Path != "/v1/fail" && r.URL.Path != "/v1/slow" {
		http.NotFound(w, r)
		return
	}
	if r.Method != "GET" && r.Method != "POST" {
		http.Error(w, "METHOD_UNSUPPORTED", 405)
		return
	}
	delay := 0
	if r.URL.Path == "/v1/slow" {
		delay = 1000
		if value := r.URL.Query().Get("delay_ms"); value != "" {
			n, err := strconv.Atoi(value)
			if err != nil || n < 1 || n > maxDelayMs {
				http.Error(w, "INVALID_DELAY", 400)
				return
			}
			delay = n
		}
	}
	body := http.MaxBytesReader(w, r.Body, 4096)
	bodyBytes, err := io.ReadAll(body)
	if err != nil {
		http.Error(w, "BODY_TOO_LARGE", 413)
		return
	}
	s.count(func(c *Counts) {
		c.Received++
		if r.TLS != nil {
			c.Tls.BusinessRequests++
		}
	})
	defer s.count(func(c *Counts) { c.Completed++ })
	if chained {
		status, payload := s.decide(step, order, r, bodyBytes)
		respond(s, w, status, payload)
		return
	}
	if verify {
		digest := requestDigest(r.Method, r.URL.RequestURI(), r.Header, bodyBytes)
		h.mu.Lock()
		truth := h.verified[namespace]
		truth.Received++
		expected := h.expected[namespace]
		matched := truth.Received <= len(expected) && expected[truth.Received-1] == digest && fixtureSignatureValid(r, bodyBytes)
		if matched {
			truth.Matched++
		} else {
			truth.Mismatched++
		}
		h.verified[namespace] = truth
		h.mu.Unlock()
		if matched {
			respond(s, w, 200, `{"ok":true,"code":1}`)
		} else {
			respond(s, w, 400, `{"ok":false}`)
		}
		return
	}
	fault, wait, status := s.plan(echo, delay)
	switch fault {
	case faultClosed:
		closeWithoutAnswer(w)
		return
	case faultTimeout:
		hold(r)
		return
	}
	if wait > 0 {
		timer := time.NewTimer(time.Duration(wait) * time.Millisecond)
		defer timer.Stop()
		select {
		case <-r.Context().Done():
			return
		case <-timer.C:
		}
	}
	// A client cancellation during the wait did not produce a delayed answer.
	// The configuration is frozen once Received is incremented.
	if echo && s.faults.DelayMs > 0 {
		s.count(func(c *Counts) { c.Delays[wait]++ })
	}
	switch {
	case fault == faultError:
		respond(s, w, status, `{"ok":false}`)
	case fault == faultLimited:
		respond(s, w, http.StatusTooManyRequests, `{"ok":false}`)
	case r.URL.Path == "/v1/fail":
		respond(s, w, http.StatusInternalServerError, `{"ok":false}`)
	default:
		respond(s, w, http.StatusOK, `{"ok":true}`)
	}
}
