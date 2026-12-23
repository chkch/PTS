// pts-runner follows authenticated, leased HTTP plans on a provisioned node.
package main

import (
	"bytes"
	"context"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"net/netip"
	"os"
	"os/signal"
	"path/filepath"
	"syscall"
	"time"

	native "github.com/chkch/PTS/runner"
	"github.com/chkch/PTS/runner/runnerpb"
)

type configuration struct {
	NodeID              string              `json:"node_id"`
	NodeName            string              `json:"node_name"`
	Gateway             string              `json:"gateway"`
	ServerName          string              `json:"server_name"`
	CA                  string              `json:"server_ca"`
	Certificate         string              `json:"certificate"`
	Key                 string              `json:"key"`
	Root                string              `json:"root"`
	Supervisor          string              `json:"supervisor"`
	Python              string              `json:"python"`
	RuntimeSecrets      bool                `json:"runtime_secrets"`
	PublishedHTTP       bool                `json:"published_http"`
	TelemetryEndpoint   string              `json:"telemetry_endpoint"`
	TelemetryServerName string              `json:"telemetry_server_name"`
	Targets             map[string][]string `json:"targets"`
}

var errConfiguration = errors.New("RUNNER_CONFIGURATION_INVALID")

// Validate duplicate keys at every nesting level before typed decoding.
func uniqueKeys(d *json.Decoder) error {
	token, err := d.Token()
	if err != nil {
		return errConfiguration
	}
	switch token {
	case json.Delim('{'):
		seen := map[string]bool{}
		for d.More() {
			key, err := d.Token()
			name, ok := key.(string)
			if err != nil || !ok || seen[name] {
				return errConfiguration
			}
			seen[name] = true
			if err := uniqueKeys(d); err != nil {
				return err
			}
		}
		end, err := d.Token()
		if err != nil || end != json.Delim('}') {
			return errConfiguration
		}
	case json.Delim('['):
		for d.More() {
			if err := uniqueKeys(d); err != nil {
				return err
			}
		}
		end, err := d.Token()
		if err != nil || end != json.Delim(']') {
			return errConfiguration
		}
	}
	return nil
}

func readConfiguration(path string) (configuration, map[string][]netip.AddrPort, error) {
	var config configuration
	source, err := os.Open(path)
	if err != nil {
		return config, nil, errConfiguration
	}
	defer source.Close()
	raw, err := io.ReadAll(io.LimitReader(source, 64*1024+1))
	if err != nil || len(raw) > 64*1024 {
		return config, nil, errConfiguration
	}
	validator := json.NewDecoder(bytes.NewReader(raw))
	if uniqueKeys(validator) != nil {
		return config, nil, errConfiguration
	}
	if _, err := validator.Token(); err != io.EOF {
		return config, nil, errConfiguration
	}
	decoder := json.NewDecoder(bytes.NewReader(raw))
	decoder.DisallowUnknownFields()
	if decoder.Decode(&config) != nil || config.NodeID == "" || config.NodeName == "" ||
		config.Gateway == "" || config.ServerName == "" || len(config.Targets) == 0 {
		return config, nil, errConfiguration
	}
	if config.RuntimeSecrets && !config.PublishedHTTP {
		return config, nil, errConfiguration
	}
	for _, path := range []string{config.CA, config.Certificate, config.Key, config.Root, config.Supervisor, config.Python} {
		if !filepath.IsAbs(path) {
			return config, nil, errConfiguration
		}
	}
	key, err := os.Stat(config.Key)
	if err != nil || !key.Mode().IsRegular() || key.Mode().Perm()&0077 != 0 {
		return config, nil, errConfiguration
	}
	targets := make(map[string][]netip.AddrPort, len(config.Targets))
	for origin, endpoints := range config.Targets {
		for _, endpoint := range endpoints {
			address, err := netip.ParseAddrPort(endpoint)
			if err != nil {
				return config, nil, errConfiguration
			}
			targets[origin] = append(targets[origin], address)
		}
		if _, err := native.NewTargetClient(origin, targets[origin], func(context.Context) error { return nil }); err != nil {
			return config, nil, errConfiguration
		}
	}
	return config, targets, nil
}

func run(ctx context.Context, path string) (code int) {
	config, targets, err := readConfiguration(path)
	if err != nil {
		fmt.Fprintln(os.Stderr, errConfiguration)
		return 2
	}
	ca, err := os.ReadFile(config.CA)
	roots := x509.NewCertPool()
	if err != nil || !roots.AppendCertsFromPEM(ca) {
		fmt.Fprintln(os.Stderr, errConfiguration)
		return 2
	}
	pair, err := tls.LoadX509KeyPair(config.Certificate, config.Key)
	if err != nil {
		fmt.Fprintln(os.Stderr, errConfiguration)
		return 2
	}
	gateway, err := native.NewRunnerGateway(config.Gateway, config.ServerName, roots, pair)
	if err != nil {
		fmt.Fprintln(os.Stderr, errConfiguration)
		return 2
	}
	defer gateway.Close()
	local, err := native.NewSupervised(config.Root, config.Supervisor)
	if err != nil {
		fmt.Fprintln(os.Stderr, "RUNNER_EXECUTOR_UNAVAILABLE")
		return 2
	}
	defer func() {
		closing, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		if local.Close(closing) != nil {
			fmt.Fprintln(os.Stderr, "RUNNER_SHUTDOWN_UNCONFIRMED")
			code = 1
		}
	}()
	if os.Setenv("PTS_RUNNER_METRICS_DB", filepath.Join(local.Root(), "metrics.sqlite")) != nil {
		fmt.Fprintln(os.Stderr, errConfiguration)
		return 2
	}
	preparer, err := native.NewPlanPreparer(config.Python)
	if err != nil {
		fmt.Fprintln(os.Stderr, errConfiguration)
		return 2
	}
	registration := &runnerpb.RegisterRequest{NodeId: config.NodeID, NodeName: config.NodeName, AgentVersion: "0.1.0"}
	if config.TelemetryEndpoint != "" {
		uploadCtx, cancelUpload := context.WithCancel(ctx)
		done := make(chan struct{})
		go func() {
			defer close(done)
			followTelemetry(uploadCtx, config, filepath.Join(local.Root(), "metrics.sqlite"))
		}()
		defer func() { cancelUpload(); <-done }()
	}
	delay := 250 * time.Millisecond
	for ctx.Err() == nil {
		if config.RuntimeSecrets {
			err = gateway.FollowPublishedPreparedPlansWithSecrets(ctx, local, registration, targets, preparer)
		} else if config.PublishedHTTP {
			err = gateway.FollowPublishedPreparedPlans(ctx, local, registration, targets, preparer)
		} else {
			err = gateway.FollowPreparedPlans(ctx, local, registration, targets, preparer)
		}
		if ctx.Err() != nil {
			break
		}
		fmt.Fprintln(os.Stderr, "RUNNER_SESSION_UNAVAILABLE")
		// A reconnect always reconciles first; the persistent execution root keeps claims.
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
	return 0
}

func main() {
	path := flag.String("config", "", "Operator-owned JSON configuration")
	flag.Parse()
	if *path == "" || flag.NArg() != 0 {
		fmt.Fprintln(os.Stderr, errConfiguration)
		os.Exit(2)
	}
	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGTERM, syscall.SIGINT)
	code := run(ctx, *path)
	stop()
	os.Exit(code)
}
