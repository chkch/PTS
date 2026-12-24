package nativeexecutor

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"github.com/chkch/PTS/runner/runnerpb"
	"io"
	"net"
	"net/http/httptrace"
	"os/exec"
	"path/filepath"
	"sync"
	"sync/atomic"
	"time"
)

const maxSerialSnapshotBytes = 256 * 1024

// Wire JSON may escape values; Python separately checks canonical plan/data limits.
const maxSerialInitialBytes = 2 * 1024 * 1024

var errSerialRuntime = errors.New("serial transaction runtime rejected the operation")

// Calls on this private bridge are sequential and covered by the lease deadline.
type serialSession struct {
	ctx        context.Context
	process    *exec.Cmd
	input      io.WriteCloser
	output     *bufio.Scanner
	closeOnce  sync.Once
	planDigest string
	count      int
	nextNumber int32
	pending    bool
	closed     bool
}
type serialFrame struct {
	Status        string                       `json:"status"`
	Code          string                       `json:"code"`
	Step          *runnerpb.SerialStepIdentity `json:"step"`
	Method        string                       `json:"method"`
	URL           string                       `json:"url"`
	Headers       map[string]string            `json:"headers"`
	Body          *string                      `json:"body"`
	ConnectMS     int64                        `json:"connect_timeout_ms"`
	RequestMS     int64                        `json:"request_timeout_ms"`
	SecretHeaders []runtimeSecretHeader        `json:"secret_headers"`
}
type serialRuntimeRequest struct {
	identity *runnerpb.SerialStepIdentity
	row      PreparedPlanRow
	session  *serialSession
}

func (r *serialRuntimeRequest) String() string {
	return fmt.Sprintf("serial step %d", r.identity.GetStepNumber())
}
func (r *serialRuntimeRequest) GoString() string { return r.String() }

func newSerialSession(ctx context.Context, python string, snapshot []byte, planDigest string) (*serialSession, error) {
	if _, ok := ctx.Deadline(); !ok || ctx.Err() != nil || !filepath.IsAbs(python) ||
		!datasetDigest.MatchString(planDigest) || len(snapshot) > maxSerialInitialBytes {
		return nil, ErrInvalid
	}
	type scenario struct {
		Payload struct {
			Steps []json.RawMessage `json:"steps"`
		} `json:"payload"`
	}
	var document struct {
		Kind string `json:"kind"`
		scenario
		Snapshot scenario `json:"snapshot"`
		Plan     *struct {
			Kind     string   `json:"kind"`
			Snapshot scenario `json:"snapshot"`
		} `json:"plan"`
		Data json.RawMessage `json:"data"`
	}
	compact := new(bytes.Buffer)
	if json.Unmarshal(snapshot, &document) != nil || json.Compact(compact, snapshot) != nil {
		return nil, ErrInvalid
	}
	count := len(document.Payload.Steps)
	if document.Plan != nil {
		if document.Kind != "" || document.Plan.Kind != "serial" || len(document.Data) == 0 {
			return nil, ErrInvalid
		}
		count = len(document.Plan.Snapshot.Payload.Steps)
	} else if document.Kind == "serial" {
		count = len(document.Snapshot.Payload.Steps)
	} else if document.Kind != "" {
		return nil, ErrInvalid
	}
	if count < 1 || count > 100 {
		return nil, ErrInvalid
	}
	process := exec.CommandContext(ctx, python, "-I", "-m", "pts_platform.serial_runtime")
	process.WaitDelay = time.Second
	process.Stderr = io.Discard
	input, err := process.StdinPipe()
	if err != nil {
		return nil, errSerialRuntime
	}
	output, err := process.StdoutPipe()
	if err != nil {
		input.Close()
		return nil, errSerialRuntime
	}
	if process.Start() != nil {
		input.Close()
		output.Close()
		return nil, errSerialRuntime
	}
	scanner := bufio.NewScanner(output)
	scanner.Buffer(make([]byte, 64*1024), maxSerialSnapshotBytes+1024)
	s := &serialSession{ctx: ctx, process: process, input: input, output: scanner, planDigest: planDigest, count: count, nextNumber: 1}
	if _, err = input.Write(append(compact.Bytes(), '\n')); err != nil {
		s.close()
		return nil, errSerialRuntime
	}
	frame, err := s.read()
	if err != nil || frame.Status != "ready" {
		s.close()
		return nil, errSerialRuntime
	}
	return s, nil
}
func (s *serialSession) close() {
	s.closeOnce.Do(func() {
		s.closed = true
		s.input.Close()
		done := make(chan struct{})
		go func() { _ = s.process.Wait(); close(done) }()
		select {
		case <-done:
		case <-time.After(time.Second):
			_ = s.process.Process.Kill()
			<-done
		}
	})
}
func (s *serialSession) read() (serialFrame, error) {
	var frame serialFrame
	if !s.output.Scan() {
		return frame, errSerialRuntime
	}
	data := s.output.Bytes()
	if _, err := snapshotObject(data); err != nil {
		return frame, errSerialRuntime
	}
	decoder := json.NewDecoder(bytes.NewReader(data))
	decoder.DisallowUnknownFields()
	if decoder.Decode(&frame) != nil || frame.Status == "error" {
		return frame, errSerialRuntime
	}
	return frame, nil
}
func (s *serialSession) exchange(request any) (serialFrame, error) {
	if s.closed || s.ctx.Err() != nil {
		s.close()
		return serialFrame{}, errSerialRuntime
	}
	if json.NewEncoder(s.input).Encode(request) != nil {
		s.close()
		return serialFrame{}, errSerialRuntime
	}
	frame, err := s.read()
	if err != nil {
		s.close()
	}
	return frame, err
}
func (s *serialSession) next() (*serialRuntimeRequest, error) {
	if s.pending {
		s.close()
		return nil, errSerialRuntime
	}
	frame, err := s.exchange(map[string]string{"operation": "prepare"})
	if err != nil {
		return nil, err
	}
	if frame.Status == "complete" && int(s.nextNumber) == s.count+1 {
		s.close()
		return nil, nil
	}
	if frame.Status != "prepared" || frame.Step.GetPlanSha256() != s.planDigest ||
		frame.Step.GetStepNumber() != s.nextNumber || !datasetDigest.MatchString(frame.Step.GetStepSha256()) ||
		int(s.nextNumber) > s.count {
		s.close()
		return nil, errSerialRuntime
	}
	payload, err := json.Marshal(map[string]any{"connect_timeout_ms": frame.ConnectMS,
		"request_timeout_ms": frame.RequestMS, "secret_headers": frame.SecretHeaders,
		"rows": []map[string]any{{"index": 0, "method": frame.Method, "url": frame.URL, "headers": frame.Headers, "body": frame.Body}}})
	if err != nil {
		s.close()
		return nil, errSerialRuntime
	}
	prepared, err := decodePreparedPlan(&runnerpb.DatasetInput{StartRow: 0, EndRow: 1}, payload)
	if err != nil {
		s.close()
		return nil, errSerialRuntime
	}
	s.pending = true
	return &serialRuntimeRequest{identity: frame.Step, row: prepared.Rows[0], session: s}, nil
}

// Read a bounded real response; only numeric observations leave this method.
func (r *serialRuntimeRequest) execute(target *TargetClient) (httpSample, error) {
	s := r.session
	start := time.Now()
	sample := httpSample{Index: int64(r.identity.GetStepNumber()) - 1, At: start.UTC(), Status: "failed"}
	if s.closed || !s.pending || r.identity.GetStepNumber() != s.nextNumber || target == nil {
		s.close()
		return sample, errSerialRuntime
	}
	var sent atomic.Bool
	ctx := httptrace.WithClientTrace(s.ctx, &httptrace.ClientTrace{WroteRequest: func(info httptrace.WroteRequestInfo) {
		if info.Err == nil {
			sent.Store(true)
		}
	}})
	response, err := r.row.Do(ctx, target)
	var body []byte
	status := 0
	if response != nil {
		status = response.StatusCode
		var readErr error
		body, readErr = io.ReadAll(io.LimitReader(response.Body, maxResponseBytes+1))
		closeErr := response.Body.Close()
		if err == nil {
			err = readErr
		}
		if err == nil {
			err = closeErr
		}
	}
	sample.Sent = sent.Load()
	sample.BytesReceived = int64(len(body))
	if sample.Sent && r.row.request.ContentLength > 0 {
		sample.BytesSent = r.row.request.ContentLength
	}
	sample.DurationUS = time.Since(start).Microseconds()
	if err == nil && len(body) <= maxResponseBytes {
		frame, observeErr := s.exchange(struct {
			Operation  string `json:"operation"`
			Succeeded  bool   `json:"succeeded"`
			StatusCode int    `json:"status_code"`
			Body       []byte `json:"body_b64"`
		}{"observe", true, status, body})
		if observeErr == nil && frame.Status == "observed" {
			sample.Status = "success"
			s.pending = false
			s.nextNumber++
		} else {
			err = errSerialRuntime
		}
	} else if err == nil {
		err = errSerialRuntime
	}
	clear(body)
	if err != nil {
		var timeout net.Error
		if errors.Is(err, context.DeadlineExceeded) || errors.As(err, &timeout) && timeout.Timeout() {
			sample.Status = "timeout"
		}
		s.close()
		return sample, errSerialRuntime
	}
	return sample, nil
}
