package nativeexecutor

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"io"
	"net"
	"net/netip"
	"os"
	"os/exec"
	"strings"
	"syscall"
	"time"

	"github.com/chkch/PTS/runner/internal/supervisor"
	"github.com/chkch/PTS/runner/runnerpb"
	"google.golang.org/protobuf/proto"
)

const maxSerialReplyBytes = 4 * 1024 * 1024
const maxSerialRequestBytes = 128 * 1024

type serialWorkerInput struct {
	Command []byte
	Python  string
	Targets map[string][]netip.AddrPort
}
type serialWorkerRequest struct {
	Operation  string
	Deadline   time.Time
	Step       *runnerpb.SerialStepIdentity
	Succeeded  *bool
	References []runtimeSecretReference
	Sample     *httpSample
	Host       string
	Result     *serialExecutionResult
}
type serialWorkerReply struct {
	Allowed   bool
	Progress  *runnerpb.SerialProgress
	Secrets   []runtimeSecretValue
	Addresses []netip.Addr
}
type serialIPC struct {
	reader *bufio.Scanner
	writer *json.Encoder
}

func newSerialIPC(channel io.ReadWriter) *serialIPC {
	scanner := bufio.NewScanner(channel)
	scanner.Buffer(make([]byte, 64*1024), maxSerialReplyBytes+1)
	return &serialIPC{scanner, json.NewEncoder(channel)}
}
func (p *serialIPC) read(value any, limit int) error {
	if !p.reader.Scan() {
		if err := p.reader.Err(); err != nil {
			return err
		}
		return io.EOF
	}
	raw := p.reader.Bytes()
	if len(raw) > limit {
		return ErrInvalid
	}
	if _, err := snapshotObject(raw); err != nil {
		return ErrInvalid
	}
	decoder := json.NewDecoder(bytes.NewReader(raw))
	decoder.DisallowUnknownFields()
	if decoder.Decode(value) != nil {
		return ErrInvalid
	}
	return nil
}

// RunSerialWorker is a private inherited-socket mode, never a public task API.
func RunSerialWorker(channel io.ReadWriter) int {
	pipe := newSerialIPC(channel)
	var config serialWorkerInput
	var command runnerpb.RunnerCommand
	if pipe.read(&config, maxSerialInputBytes) != nil || proto.Unmarshal(config.Command, &command) != nil {
		return 1
	}
	preparer, err := NewPlanPreparer(config.Python)
	if err != nil {
		return 1
	}
	ctx, cancel := context.WithDeadline(context.Background(), command.GetLease().GetExpiresAt().AsTime())
	defer cancel()
	rows, err := preparer.prepareSerialInput(ctx, &command)
	if err != nil {
		return 1
	}
	call := func(request serialWorkerRequest) (serialWorkerReply, error) {
		var reply serialWorkerReply
		request.Deadline, _ = ctx.Deadline()
		if ctx.Err() != nil || pipe.writer.Encode(request) != nil || pipe.read(&reply, maxSerialReplyBytes) != nil || !reply.Allowed {
			return reply, errSerialExecution
		}
		return reply, ctx.Err()
	}
	hooks := serialExecutionHooks{
		authorize: func(_ context.Context, step *runnerpb.SerialStepIdentity) error {
			_, err := call(serialWorkerRequest{Operation: "authorize", Step: step})
			return err
		},
		confirm: func(_ context.Context, step *runnerpb.SerialStepIdentity, succeeded bool) (*runnerpb.SerialProgress, error) {
			reply, err := call(serialWorkerRequest{Operation: "confirm", Step: step, Succeeded: &succeeded})
			return reply.Progress, err
		},
		secrets: func(_ context.Context, step *runnerpb.SerialStepIdentity, refs []runtimeSecretReference) ([]runtimeSecretValue, error) {
			reply, err := call(serialWorkerRequest{Operation: "secrets", Step: step, References: refs})
			return reply.Secrets, err
		},
		observe: func(sample httpSample) error {
			_, err := call(serialWorkerRequest{Operation: "sample", Sample: &sample})
			return err
		},
		lookup: func(_ context.Context, _, host string) ([]netip.Addr, error) {
			reply, err := call(serialWorkerRequest{Operation: "lookup", Host: host})
			return reply.Addresses, err
		},
	}
	result, err := executeSerialRows(ctx, &command, config.Python, rows, config.Targets, hooks)
	if err != nil {
		return 1
	}
	if _, err := call(serialWorkerRequest{Operation: "complete", Result: &result}); err != nil {
		return 1
	}
	return 0
}

func serveSerialWorker(ctx context.Context, channel net.Conn, config serialWorkerInput, command *runnerpb.RunnerCommand, hooks serialExecutionHooks,
	samples *[]httpSample, result *serialExecutionResult) error {
	pipe := newSerialIPC(channel)
	if err := pipe.writer.Encode(config); err != nil {
		return err
	}
	hosts := map[string]bool{}
	for origin, endpoints := range config.Targets {
		target, err := NewTargetClient(origin, endpoints, func(context.Context) error { return ErrInvalid })
		if err != nil {
			return err
		}
		hosts[target.host] = true
	}
	var progress *runnerpb.SerialProgress
	seenSamples := map[int64]bool{}
	complete := false
	for {
		var request serialWorkerRequest
		if err := pipe.read(&request, maxSerialRequestBytes); err != nil {
			if err == io.EOF && !complete {
				return errSerialExecution
			}
			return err
		}
		if complete || request.Deadline.IsZero() || !request.Deadline.After(time.Now()) {
			return errSerialExecution
		}
		deadline := request.Deadline
		if leaseDeadline := command.GetLease().GetExpiresAt().AsTime(); leaseDeadline.Before(deadline) {
			deadline = leaseDeadline
		}
		bounded, cancel := context.WithDeadline(ctx, deadline)
		if bounded.Err() != nil {
			cancel()
			return errSerialExecution
		}
		var reply serialWorkerReply
		if request.Step != nil && (!validSerialExecutionIdentity(request.Step) || request.Step.GetPlanSha256() != command.GetSerialPlan().GetPlanSha256() ||
			request.Step.GetRowIndex() < command.GetDatasetInput().GetStartRow() || request.Step.GetRowIndex() >= command.GetDatasetInput().GetEndRow()) {
			cancel()
			return ErrInvalid
		}
		switch request.Operation {
		case "authorize":
			if request.Step != nil {
				reply.Allowed = hooks.authorize(bounded, request.Step) == nil
			}
		case "confirm":
			if request.Step != nil && request.Succeeded != nil {
				checked, err := hooks.confirm(bounded, request.Step, *request.Succeeded)
				reply.Allowed, reply.Progress = err == nil, checked
				if err == nil {
					progress = checked
				}
			}
		case "secrets":
			if request.Step != nil && hooks.secrets != nil && len(request.References) > 0 && len(request.References) <= 64 {
				values, err := hooks.secrets(bounded, request.Step, request.References)
				reply.Allowed, reply.Secrets = err == nil, values
			}
		case "lookup":
			if hosts[request.Host] {
				lookup := hooks.lookup
				if lookup == nil {
					lookup = net.DefaultResolver.LookupNetIP
				}
				addresses, err := lookup(bounded, "ip", request.Host)
				reply.Allowed, reply.Addresses = err == nil, addresses
			}
		case "sample":
			if len(*samples) < maxPlanRows*100 && validSample(request.Sample) && request.Sample.Index < maxPlanRows*100 && !seenSamples[request.Sample.Index] {
				*samples = append(*samples, *request.Sample)
				seenSamples[request.Sample.Index] = true
				reply.Allowed = true
				if hooks.observe != nil {
					reply.Allowed = hooks.observe(*request.Sample) == nil
				}
			}
		case "complete":
			value := request.Result
			if value != nil && progress != nil && progress.GetComplete() && progress.GetRowIndex() == command.GetDatasetInput().GetEndRow() && progress.GetStepNumber() == 1 &&
				value.Transactions == command.GetDatasetInput().GetEndRow()-command.GetDatasetInput().GetStartRow() && value.FailedTransactions == progress.GetFailedTransactions() &&
				value.Steps == int64(len(*samples)) && value.Steps == progress.GetRevision() {
				*result = *value
				reply.Allowed = true
				complete = true
			}
		}
		cancel()
		if err := pipe.writer.Encode(reply); err != nil {
			return err
		}
		if !reply.Allowed {
			return errSerialExecution
		}
	}
}

func (e *Executor) superviseSerialRows(ctx context.Context, command *runnerpb.RunnerCommand, preparer *PlanPreparer,
	targets map[string][]netip.AddrPort, hooks serialExecutionHooks) (State, serialExecutionResult, []httpSample, error) {
	if e == nil || e.supervisorPath == "" || preparer == nil || hooks.authorize == nil || hooks.confirm == nil || len(targets) == 0 {
		return Failed, serialExecutionResult{}, nil, ErrInvalid
	}
	if err := claimSerialCommand(ctx, e.Root(), command); err != nil {
		return Failed, serialExecutionResult{}, nil, err
	}
	return e.superviseClaimedSerialRows(ctx, command, preparer, targets, hooks)
}

// superviseClaimedSerialRows requires the caller to own a fresh persisted claim.
func (e *Executor) superviseClaimedSerialRows(ctx context.Context, command *runnerpb.RunnerCommand, preparer *PlanPreparer,
	targets map[string][]netip.AddrPort, hooks serialExecutionHooks) (State, serialExecutionResult, []httpSample, error) {
	var result serialExecutionResult
	if e == nil || e.supervisorPath == "" || preparer == nil || hooks.authorize == nil || hooks.confirm == nil || len(targets) == 0 {
		return Failed, result, nil, ErrInvalid
	}
	if err := ctx.Err(); err != nil {
		return Failed, result, nil, err
	}
	payload, err := proto.Marshal(command)
	if err != nil {
		return Failed, result, nil, ErrInvalid
	}
	config := serialWorkerInput{payload, preparer.python, targets}
	syscall.ForkLock.RLock()
	fds, err := syscall.Socketpair(syscall.AF_UNIX, syscall.SOCK_STREAM, 0)
	if err == nil {
		syscall.CloseOnExec(fds[0])
		syscall.CloseOnExec(fds[1])
	}
	syscall.ForkLock.RUnlock()
	if err != nil {
		return Failed, result, nil, err
	}
	parent := os.NewFile(uintptr(fds[0]), "serial-parent")
	child := os.NewFile(uintptr(fds[1]), "serial-worker")
	defer child.Close()
	channel, err := net.FileConn(parent)
	parent.Close()
	if err != nil {
		return Failed, result, nil, err
	}
	defer channel.Close()
	_ = channel.SetDeadline(command.GetLease().GetExpiresAt().AsTime())
	cmd := exec.Command(e.supervisorPath, e.supervisorPath, "serial-worker")
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	cmd.Stdin = child
	cmd.Env = serialWorkerEnvironment()
	watch, err := startSupervised(cmd, command.GetLease().GetExpiresAt().AsTime())
	if err != nil {
		return Failed, result, nil, err
	}
	child.Close()
	stop := context.AfterFunc(ctx, func() { watch.lifeline.Close(); channel.Close() })
	defer stop()
	finished := make(chan int, 1)
	go func() {
		_ = cmd.Wait()
		killGroup(cmd.Process.Pid, syscall.SIGKILL)
		finished <- watch.exitCode()
	}()
	var samples []httpSample
	err = serveSerialWorker(ctx, channel, config, command, hooks, &samples, &result)
	if err != io.EOF {
		watch.lifeline.Close()
	}
	code := <-finished
	watch.lifeline.Close()
	if code == supervisor.ExpiredExitCode || !time.Now().Before(command.GetLease().GetExpiresAt().AsTime()) {
		return Expired, result, samples, err
	}
	if code == 0 && err == io.EOF {
		return Completed, result, samples, nil
	}
	return Failed, result, samples, errSerialExecution
}

// The workload receives the dataset connection, never PTS control-plane settings.
func serialWorkerEnvironment() []string {
	var env []string
	for _, entry := range os.Environ() {
		if !strings.HasPrefix(entry, "PTS_") || strings.HasPrefix(entry, "PTS_RUNNER_DATASET_DSN=") {
			env = append(env, entry)
		}
	}
	return env
}
