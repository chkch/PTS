package mockhttp

import (
	"crypto/hmac"
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"io"
	"net/http"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"time"
)

type Counts struct {
	Received  int `json:"received"`
	Completed int `json:"completed"`
	Failed    int `json:"failed"`
}

type handler struct {
	mu       sync.Mutex
	counts   map[string]Counts
	expected map[string][]string
	verified map[string]Verification
}

type Verification struct {
	Received   int `json:"received"`
	Matched    int `json:"matched"`
	Mismatched int `json:"mismatched"`
}

var namespacePattern = regexp.MustCompile(`^[a-z0-9-]{1,64}$`)

func NewHandler() http.Handler {
	return &handler{counts: make(map[string]Counts),
		expected: make(map[string][]string), verified: make(map[string]Verification)}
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
	mac.Write([]byte("http://" + r.Host + r.URL.RequestURI()))
	mac.Write(body)
	mac.Write([]byte(r.Header.Get("Authorization")))
	want := hex.EncodeToString(mac.Sum(nil))
	return hmac.Equal([]byte(provided), []byte(want))
}

func (h *handler) ServeHTTP(w http.ResponseWriter, r *http.Request) {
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
	if r.URL.Path == "/__admin/stats" && r.Method == http.MethodGet {
		h.mu.Lock()
		counts := h.counts[namespace]
		h.mu.Unlock()
		json.NewEncoder(w).Encode(counts)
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
		if err := decoder.Decode(&input); err != nil || len(input.Digests) == 0 || len(input.Digests) > 20 {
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
	if !verify && r.URL.Path != "/v1/echo" && r.URL.Path != "/v1/fail" && r.URL.Path != "/v1/slow" {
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
			if err != nil || n < 1 || n > 2000 {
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
	h.mu.Lock()
	count := h.counts[namespace]
	count.Received++
	h.counts[namespace] = count
	h.mu.Unlock()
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
		count = h.counts[namespace]
		count.Completed++
		if !matched {
			count.Failed++
		}
		h.counts[namespace] = count
		h.mu.Unlock()
		if !matched {
			w.WriteHeader(400)
			io.WriteString(w, `{"ok":false}`)
			return
		}
		io.WriteString(w, `{"ok":true,"code":1}`)
		return
	}
	if delay > 0 {
		timer := time.NewTimer(time.Duration(delay) * time.Millisecond)
		defer timer.Stop()
		select {
		case <-r.Context().Done():
			return
		case <-timer.C:
		}
	}
	failed := r.URL.Path == "/v1/fail"
	h.mu.Lock()
	count = h.counts[namespace]
	count.Completed++
	if failed {
		count.Failed++
	}
	h.counts[namespace] = count
	h.mu.Unlock()
	if failed {
		w.WriteHeader(500)
		io.WriteString(w, `{"ok":false}`)
	} else {
		io.WriteString(w, `{"ok":true}`)
	}
}
