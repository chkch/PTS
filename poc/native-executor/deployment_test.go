package nativeexecutor

import (
	"bufio"
	"context"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"fmt"
	"os"
	"testing"
	"time"

	"github.com/chkch/PTS/poc/native-executor/runnerpb"
)

// TestDeploymentRunnerProcess runs in its own process under the PostgreSQL deployment test.
func TestDeploymentRunnerProcess(t *testing.T) {
	configPath := os.Getenv("PTS_TEST_DEPLOYMENT_RUNNER")
	if configPath == "" {
		t.Skip("deployment subprocess fixture")
	}
	var config struct {
		Target, ServerCA, Certificate, Key, Root, Supervisor, PIDs string
		Token, Revision                                            uint64
		Deadline                                                   time.Time
	}
	data, err := os.ReadFile(configPath)
	if err != nil {
		t.Fatal(err)
	}
	if err := json.Unmarshal(data, &config); err != nil {
		t.Fatal(err)
	}
	pem, err := os.ReadFile(config.ServerCA)
	if err != nil {
		t.Fatal(err)
	}
	roots := x509.NewCertPool()
	if !roots.AppendCertsFromPEM(pem) {
		t.Fatal("invalid server CA")
	}
	pair, err := tls.LoadX509KeyPair(config.Certificate, config.Key)
	if err != nil {
		t.Fatal(err)
	}
	local, err := NewSupervised(config.Root, config.Supervisor)
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	defer local.Close(ctx)
	registration := &runnerpb.RegisterRequest{NodeId: "n1", NodeName: "n1", AgentVersion: "test"}
	connect := func() *RunnerGateway {
		gateway, err := NewRunnerGateway(config.Target, "localhost", roots, pair)
		if err != nil {
			t.Fatal(err)
		}
		return gateway
	}
	reconcile := func() {
		gateway := connect()
		defer gateway.Close()
		if err := gateway.Reconcile(ctx, local, registration); err != nil {
			t.Fatal(err)
		}
		fmt.Println("reconciled")
	}
	if config.Token == 0 {
		reconcile()
		return
	}

	id, err := local.PrepareLease(Spec{
		Executable: "/bin/sh", Args: []string{"-c",
			"trap '' TERM; sleep 30 & p=$!; printf '%s %s' \"$$\" \"$p\" > \"$1\"; wait \"$p\"",
			"fixture", config.PIDs},
		FencingToken: config.Token, Revision: config.Revision, LeaseDeadline: config.Deadline,
	})
	if err != nil {
		t.Fatal(err)
	}
	if err := local.Start(id, config.Token); err != nil {
		t.Fatal(err)
	}
	gateway := connect()
	defer gateway.Close()
	go func() {
		if err := gateway.FollowCommands(ctx, local, registration); err != nil && ctx.Err() == nil {
			fmt.Printf("control disconnected: %v\n", err)
		}
	}()
	finished := make(chan struct{})
	go func() {
		defer close(finished)
		status, err := local.Wait(ctx, id)
		if err == nil {
			fmt.Printf("local %s %dms\n", status.State, time.Since(config.Deadline).Milliseconds())
		}
	}()

	input := bufio.NewScanner(os.Stdin)
	if !input.Scan() {
		t.Fatal("expected a test control command")
	}
	switch input.Text() {
	case "stop":
		if _, err := local.StopLease(ctx, config.Token); err != nil {
			t.Fatal(err)
		}
	case "reconcile":
	default:
		t.Fatalf("unknown test control command %q", input.Text())
	}
	<-finished
	reconcile()
}
