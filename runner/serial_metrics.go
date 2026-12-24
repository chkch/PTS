package nativeexecutor

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"time"

	"github.com/chkch/PTS/runner/runnerpb"
	"google.golang.org/protobuf/encoding/protojson"
)

func sealSerialMetrics(command *runnerpb.RunnerCommand, preparer *PlanPreparer, samples []httpSample, result serialExecutionResult, complete bool) error {
	spool := os.Getenv("PTS_RUNNER_METRICS_DB")
	if spool == "" {
		return nil
	}
	if !filepath.IsAbs(spool) || preparer == nil || preparer.python == "" {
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
		Command    json.RawMessage       `json:"command"`
		Samples    []httpSample          `json:"samples"`
		Summary    serialExecutionResult `json:"summary"`
		Complete   bool                  `json:"complete"`
		FinishedAt time.Time             `json:"finished_at"`
	}{payload, samples, result, complete, time.Now().UTC()})
	if err != nil || len(body) > maxSerialInputBytes {
		return ErrInvalid
	}
	// Traffic has ended. Local persistence cannot renew or extend its target lease.
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	process := exec.CommandContext(ctx, preparer.python, "-I", "-m", "pts_platform.serial_metrics", "--spool", spool)
	process.Stdin = bytes.NewReader(body)
	if process.Run() != nil {
		return errors.New("serial metrics persistence failed")
	}
	return nil
}
