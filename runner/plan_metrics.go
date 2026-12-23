package nativeexecutor

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"net"
	"net/http/httptrace"
	"os"
	"os/exec"
	"path/filepath"
	"sync/atomic"
	"time"

	"github.com/chkch/PTS/runner/runnerpb"
	"google.golang.org/protobuf/encoding/protojson"
)

const maxResponseBytes = 1024 * 1024

// Samples contain no URLs, request/response bodies, headers or error strings.
type httpSample struct {
	Index         int64     `json:"index"`
	At            time.Time `json:"at"`
	Sent          bool      `json:"sent"`
	Status        string    `json:"status"`
	DurationUS    int64     `json:"duration_us"`
	BytesSent     int64     `json:"bytes_sent"`
	BytesReceived int64     `json:"bytes_received"`
}

func observeRequest(ctx context.Context, row PreparedPlanRow, target *TargetClient) httpSample {
	start := time.Now()
	sample := httpSample{Index: row.Index, At: start.UTC(), Status: "failed"}
	var sent atomic.Bool
	traced := httptrace.WithClientTrace(ctx, &httptrace.ClientTrace{WroteRequest: func(info httptrace.WroteRequestInfo) {
		if info.Err == nil {
			sent.Store(true)
		}
	}})
	response, err := row.Do(traced, target)
	if response != nil {
		count, readErr := io.Copy(io.Discard, io.LimitReader(response.Body, maxResponseBytes+1))
		closeErr := response.Body.Close()
		sample.BytesReceived = count
		if err == nil {
			err = readErr
		}
		if err == nil {
			err = closeErr
		}
		if err == nil && count <= maxResponseBytes && response.StatusCode >= 200 && response.StatusCode < 300 {
			sample.Status = "success"
		}
	}
	sample.Sent = sent.Load()
	if sample.Sent && row.request != nil && row.request.ContentLength > 0 {
		sample.BytesSent = row.request.ContentLength
	}
	var timeout net.Error
	if errors.Is(err, context.DeadlineExceeded) || (errors.As(err, &timeout) && timeout.Timeout()) {
		sample.Status = "timeout"
	}
	sample.DurationUS = time.Since(start).Microseconds()
	return sample
}

func validSample(sample *httpSample) bool {
	return sample != nil && sample.Index >= 0 && !sample.At.IsZero() && sample.DurationUS >= 0 &&
		sample.BytesSent >= 0 && sample.BytesReceived >= 0 && sample.BytesReceived <= maxResponseBytes+1 &&
		(sample.Status == "success" || sample.Status == "failed" || sample.Status == "timeout") &&
		(sample.Sent || (sample.Status != "success" && sample.BytesSent == 0 && sample.BytesReceived == 0))
}

func sealPlanMetrics(command *runnerpb.RunnerCommand, preparer *PlanPreparer, samples []httpSample, complete bool) error {
	spool := os.Getenv("PTS_RUNNER_METRICS_DB")
	if spool == "" {
		return nil
	}
	if !filepath.IsAbs(spool) {
		return ErrInvalid
	}
	payload, err := protojson.Marshal(command)
	if err != nil {
		return ErrInvalid
	}
	if samples == nil {
		samples = []httpSample{}
	}
	body, err := json.Marshal(struct {
		Command    json.RawMessage `json:"command"`
		Samples    []httpSample    `json:"samples"`
		Complete   bool            `json:"complete"`
		FinishedAt time.Time       `json:"finished_at"`
	}{payload, samples, complete, time.Now().UTC()})
	if err != nil {
		return ErrInvalid
	}
	// Target traffic has ended; bounded local persistence does not extend its lease.
	bounded, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	process := exec.CommandContext(bounded, preparer.python, "-I", "-m", "pts_platform.native_metrics", "--spool", spool)
	process.Stdin = bytes.NewReader(body)
	if process.Run() != nil {
		return errors.New("formal metrics persistence failed")
	}
	return nil
}
