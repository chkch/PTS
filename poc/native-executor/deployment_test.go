package nativeexecutor

import (
	"bufio"
	"context"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/chkch/PTS/poc/native-executor/runnerpb"
	"google.golang.org/grpc/codes"
	grpcstatus "google.golang.org/grpc/status"
	"google.golang.org/protobuf/encoding/protojson"
	"google.golang.org/protobuf/proto"
)

// TestDeploymentRunnerProcess runs in its own process under the PostgreSQL deployment test.
func TestDeploymentRunnerProcess(t *testing.T) {
	configPath := os.Getenv("PTS_TEST_DEPLOYMENT_RUNNER")
	if configPath == "" {
		t.Skip("deployment subprocess fixture")
	}
	var config struct {
		Target, ServerCA, Certificate, Key, Root, Supervisor, PIDs string
		Node, WorkloadHost, Shard                                  string
		Token, Revision, Attempt                                   uint64
		Deadline                                                   time.Time
		Dataset                                                    bool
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
	registration := &runnerpb.RegisterRequest{NodeId: config.Node, NodeName: config.Node, AgentVersion: "test"}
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
	if config.Dataset && config.WorkloadHost != "" {
		gateway := connect()
		defer gateway.Close()
		testDeploymentDatasetWorkload(t, ctx, gateway, local, registration, config.WorkloadHost)
		return
	}
	if config.Dataset {
		gateway := connect()
		defer gateway.Close()
		retry := errors.New("disconnect before ACK")
		attempts := 0
		preparer, err := NewDatasetPreparer(os.Getenv("PTS_TEST_DATASET_PYTHON"))
		if err != nil {
			t.Fatal(err)
		}
		var firstReader *DatasetReader
		handle := func(ctx context.Context, command *runnerpb.RunnerCommand) error {
			deadline, ok := ctx.Deadline()
			if !ok || !deadline.Equal(command.GetLease().GetExpiresAt().AsTime()) {
				return errors.New("handler context does not match lease deadline")
			}
			encoded, err := protojson.Marshal(command)
			if err != nil {
				return err
			}
			fmt.Printf("dataset command %s\n", encoded)
			attempts++
			if attempts == 1 {
				for _, field := range []string{"content", "schema"} {
					invalid := proto.CloneOf(command)
					ref := invalid.DatasetInput.Ref
					if field == "content" {
						ref.ContentSha256 = strings.Repeat("0", 64)
					} else {
						ref.SchemaSha256 = strings.Repeat("0", 64)
					}
					if _, err := preparer.Prepare(ctx, invalid); err == nil {
						return fmt.Errorf("accepted mismatched %s digest", field)
					}
				}
			}
			reader, err := preparer.Prepare(ctx, command)
			if err != nil {
				return err
			}
			if attempts == 1 {
				firstReader = reader
			} else if reader != firstReader {
				return errors.New("replay replaced the dataset reader")
			}
			row, err := reader.NextRow()
			if err != nil {
				return err
			}
			columns := reader.Columns()
			if len(columns) != 1 || columns[0] != "account" ||
				string(row.Values[0]) != strconv.Quote(fmt.Sprintf("old-%d", row.Index)) {
				return errors.New("prepared row does not match the pinned version")
			}
			fmt.Printf("dataset row %d\n", row.Index)
			if attempts == 1 {
				return retry
			}
			var exhausted *DatasetExhausted
			if _, err := reader.NextRow(); !errors.As(err, &exhausted) || exhausted.Action != "stop_run" {
				return errors.New("expected stop_run exhaustion")
			}
			return nil
		}
		if err := gateway.FollowDatasetCommands(ctx, local, registration, handle); !errors.Is(err, retry) {
			t.Fatalf("expected disconnect before ACK: %v", err)
		}
		if err := gateway.FollowDatasetCommands(ctx, local, registration, handle); err != nil {
			t.Fatal(err)
		}
		return
	}
	if config.Token == 0 {
		reconcile()
		return
	}

	child := []string{"sleep", "30"}
	if config.WorkloadHost != "" {
		child = []string{"python", "/runner/runner_topology.py", "workload", config.WorkloadHost,
			config.Node, strconv.FormatUint(config.Attempt, 10), strconv.FormatUint(config.Token, 10),
			config.Shard}
	}
	args := append([]string{"-c",
		`trap '' TERM; pids=$1; shift; "$@" & p=$!; printf '%s %s' "$$" "$p" > "$pids"; wait "$p"`,
		"fixture", config.PIDs}, child...)
	id, err := local.PrepareLease(Spec{
		Executable: "/bin/sh", Args: args,
		FencingToken: config.Token, Revision: config.Revision, LeaseDeadline: config.Deadline,
	})
	if err != nil {
		t.Fatal(err)
	}
	if err := local.Start(id, config.Token); err != nil {
		t.Fatal(err)
	}
	fmt.Printf("fixture runner-pid %d\n", os.Getpid())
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

func testDeploymentDatasetWorkload(
	t *testing.T, ctx context.Context, gateway *RunnerGateway, local *Executor,
	registration *runnerpb.RegisterRequest, target string,
) {
	python := os.Getenv("PTS_TEST_DATASET_PYTHON")
	preparer, err := NewDatasetPreparer(python)
	if err != nil {
		t.Fatal(err)
	}
	workload, err := NewDatasetWorkload(local, preparer, python,
		filepath.Join(filepath.Dir(local.Root()), "dataset_workload.py"), target)
	if err != nil {
		t.Fatal(err)
	}
	disconnected := errors.New("disconnect before workload ACK")
	var id string
	err = gateway.FollowDatasetCommands(ctx, local, registration, func(ctx context.Context, cmd *runnerpb.RunnerCommand) error {
		if err := workload.Handle(ctx, cmd); err != nil {
			return err
		}
		id = leaseRunID(uint64(cmd.GetLease().GetFencingToken()))
		return disconnected
	})
	if errors.Is(err, ErrConflict) {
		fmt.Println("dataset restart blocked")
		return
	}
	if !errors.Is(err, disconnected) {
		t.Fatalf("expected disconnect after start: %v", err)
	}
	fmt.Println("dataset disconnected before ACK")

	input := bufio.NewScanner(os.Stdin)
	if !input.Scan() {
		t.Fatal("expected a dataset test control command")
	}
	mode := input.Text()
	switch mode {
	case "resume":
		session, cancel := context.WithCancel(ctx)
		defer cancel()
		followed := make(chan error, 1)
		go func() {
			followed <- gateway.FollowDatasetCommands(session, local, registration,
				func(ctx context.Context, cmd *runnerpb.RunnerCommand) error {
					if err := workload.Handle(ctx, cmd); err != nil {
						return err
					}
					status, err := local.Status(id)
					if err != nil {
						return err
					}
					lease := cmd.GetLease()
					if status.Revision != 1 || lease.GetRevision() != 1 ||
						!status.LeaseDeadline.Equal(lease.GetExpiresAt().AsTime()) {
						return errors.New("replay did not update the supervised lease")
					}
					return nil
				})
		}()
		defer func() {
			cancel()
			if err := <-followed; err != nil && !errors.Is(err, context.Canceled) &&
				grpcstatus.Code(err) != codes.Canceled {
				t.Errorf("follow dataset replay: %v", err)
			}
		}()
	case "wait", "reconnect":
	default:
		t.Fatalf("unknown dataset test control command %q", input.Text())
	}
	status, err := local.Wait(ctx, id)
	if err != nil {
		t.Fatal(err)
	}
	fmt.Printf("dataset finished %s %s\n", status.State, status.DatasetExhaustion)
	switch mode {
	case "resume":
		if !input.Scan() || input.Text() != "finish" {
			t.Fatal("expected completion acknowledgment from the deployment test")
		}
	case "reconnect":
		if err := gateway.Reconcile(ctx, local, registration); err != nil {
			t.Fatal(err)
		}
	}
}
