package main

import (
	"context"
	"fmt"
	"os"
	"os/exec"
	"syscall"
	"time"
)

// The uploader owns only durable telemetry, never target execution or lease renewals.
func followTelemetry(ctx context.Context, config configuration, spool string) {
	serverName := config.TelemetryServerName
	if serverName == "" {
		serverName = config.ServerName
	}
	delay := 250 * time.Millisecond
	for ctx.Err() == nil {
		child := exec.CommandContext(ctx, config.Python, "-I", "-m", "pts_platform.telemetry_uploader",
			"--spool", spool, "--endpoint", config.TelemetryEndpoint,
			"--server-name", serverName, "--gateway-ca", config.CA,
			"--runner-chain", config.Certificate, "--runner-key", config.Key)
		child.Cancel = func() error { return child.Process.Signal(syscall.SIGTERM) }
		child.WaitDelay = 3 * time.Second
		// Library/driver diagnostics may include remote details; expose only a fixed code.
		_ = child.Run()
		if ctx.Err() != nil {
			return
		}
		fmt.Fprintln(os.Stderr, "RUNNER_TELEMETRY_UNAVAILABLE")
		timer := time.NewTimer(delay)
		select {
		case <-ctx.Done():
			timer.Stop()
		case <-timer.C:
		}
		if delay < 5*time.Second {
			delay *= 2
		}
		if delay > 5*time.Second {
			delay = 5 * time.Second
		}
	}
}
