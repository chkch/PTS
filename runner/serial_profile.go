package nativeexecutor

import (
	"context"
	"io"
	"os/exec"
	"path/filepath"
	"strings"
	"time"
)

// SerialRuntimeProfile changes when the paired private execution contract changes.
const SerialRuntimeProfile = "pts-serial-runtime-v1"

func checkSerialRuntime(ctx context.Context, local *Executor, preparer *PlanPreparer) error {
	if local == nil || !filepath.IsAbs(local.supervisorPath) || preparer == nil || !filepath.IsAbs(preparer.python) {
		return ErrInvalid
	}
	bounded, cancel := context.WithTimeout(ctx, 3*time.Second)
	defer cancel()
	for _, args := range [][]string{{preparer.python, "-I", "-m", "pts_platform.datasets.serial_input", "--runtime-profile"}, {local.supervisorPath, "serial-runtime-profile"}} {
		if bounded.Err() != nil {
			return ErrInvalid
		}
		process := exec.CommandContext(bounded, args[0], args[1:]...)
		process.Stderr = io.Discard
		process.WaitDelay = time.Second
		pipe, err := process.StdoutPipe()
		if err != nil {
			return ErrInvalid
		}
		if process.Start() != nil {
			pipe.Close()
			return ErrInvalid
		}
		output, readErr := io.ReadAll(io.LimitReader(pipe, 1025))
		if readErr != nil || len(output) > 1024 {
			_ = process.Process.Kill()
		}
		waitErr := process.Wait()
		if readErr != nil || waitErr != nil || len(output) > 1024 || strings.TrimSpace(string(output)) != SerialRuntimeProfile || bounded.Err() != nil {
			return ErrInvalid
		}
	}
	return nil
}
