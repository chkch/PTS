package mockhttp

import (
	"encoding/json"
	"io"
	"net/http"
	"regexp"
	"strconv"
	"sync"
	"time"
)

type Counts struct {
	Received  int `json:"received"`
	Completed int `json:"completed"`
	Failed    int `json:"failed"`
}

type handler struct {
	mu     sync.Mutex
	counts map[string]Counts
}

var namespacePattern = regexp.MustCompile(`^[a-z0-9-]{1,64}$`)

func NewHandler() http.Handler { return &handler{counts: make(map[string]Counts)} }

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
	if r.URL.Path != "/v1/echo" && r.URL.Path != "/v1/fail" && r.URL.Path != "/v1/slow" {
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
	if _, err := io.ReadAll(body); err != nil {
		http.Error(w, "BODY_TOO_LARGE", 413)
		return
	}
	h.mu.Lock()
	count := h.counts[namespace]
	count.Received++
	h.counts[namespace] = count
	h.mu.Unlock()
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
