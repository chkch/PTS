package nativeexecutor

import (
	"context"
	"encoding/json"
	"io"
	"net"
	"net/netip"
	"os"
	"os/exec"
	"syscall"
	"time"

	"github.com/chkch/PTS/runner/internal/supervisor"
	"github.com/chkch/PTS/runner/runnerpb"
	"google.golang.org/protobuf/proto"
)

type formalWorkerInput struct {
	Command   []byte
	Python    string
	Endpoints []netip.AddrPort
}

type workerRequest struct {
	Operation string
	Deadline  time.Time
	Sample    *httpSample
	Secrets   []runtimeSecretReference
}

type workerReply struct {
	Allowed   bool
	Addresses []netip.Addr
	Secrets   []runtimeSecretValue
}

// RunFormalWorker is the private workload mode of the locally configured
// lease-supervisor binary. Its only control channel is inherited on stdin.
func RunFormalWorker(channel io.ReadWriter) int {
	input, output := json.NewDecoder(channel), json.NewEncoder(channel)
	var config formalWorkerInput
	var command runnerpb.RunnerCommand
	if input.Decode(&config) != nil || proto.Unmarshal(config.Command, &command) != nil {
		return 1
	}
	preparer, err := NewPlanPreparer(config.Python)
	if err != nil {
		return 1
	}
	call := func(ctx context.Context, operation string) (workerReply, error) {
		var reply workerReply
		deadline, _ := ctx.Deadline()
		if output.Encode(workerRequest{Operation: operation, Deadline: deadline}) != nil ||
			input.Decode(&reply) != nil || !reply.Allowed {
			return reply, errTargetDenied
		}
		return reply, ctx.Err()
	}
	target, err := NewTargetClient(command.GetFormalPlan().GetTargetOrigin(), config.Endpoints,
		func(ctx context.Context) error {
			_, err := call(ctx, "authorize")
			return err
		})
	if err != nil {
		return 1
	}
	target.lookup = func(ctx context.Context, _, _ string) ([]netip.Addr, error) {
		reply, err := call(ctx, "lookup")
		return reply.Addresses, err
	}
	target.resolveSecrets = func(ctx context.Context, refs []runtimeSecretReference) ([]runtimeSecretValue, error) {
		var reply workerReply
		deadline, _ := ctx.Deadline()
		if output.Encode(workerRequest{Operation: "secrets", Deadline: deadline, Secrets: refs}) != nil || input.Decode(&reply) != nil || !reply.Allowed {
			return nil, errTargetDenied
		}
		return reply.Secrets, ctx.Err()
	}
	report := func(sample httpSample) error {
		var reply workerReply
		if output.Encode(workerRequest{Operation: "sample", Sample: &sample}) != nil || input.Decode(&reply) != nil || !reply.Allowed {
			return ErrInvalid
		}
		return nil
	}
	state, _ := executePreparedPlan(context.Background(), &command, target, preparer, report)
	if state != Completed {
		return 1
	}
	return 0
}

func serveFormalWorker(ctx context.Context, channel net.Conn, config formalWorkerInput, target *TargetClient, samples *[]httpSample) error {
	output, input := json.NewEncoder(channel), json.NewDecoder(channel)
	if err := output.Encode(config); err != nil {
		return err
	}
	for {
		var request workerRequest
		if err := input.Decode(&request); err != nil {
			return err
		}
		bounded, cancel := context.WithDeadline(ctx, request.Deadline)
		var reply workerReply
		switch request.Operation {
		case "secrets":
			if target.resolveSecrets != nil && len(request.Secrets) > 0 && len(request.Secrets) <= 64 {
				values, err := target.resolveSecrets(bounded, request.Secrets)
				reply.Allowed, reply.Secrets = err == nil, values
			}
		case "sample":
			if len(*samples) >= maxPlanRows || !validSample(request.Sample) {
				cancel()
				return ErrInvalid
			}
			*samples = append(*samples, *request.Sample)
			reply.Allowed = true
		case "lookup":
			addresses, err := target.lookup(bounded, "ip", target.host)
			reply = workerReply{Allowed: err == nil, Addresses: addresses}
		case "authorize":
			reply.Allowed = target.authorize(bounded) == nil
		}
		cancel()
		if err := output.Encode(reply); err != nil {
			return err
		}
	}
}

func (e *Executor) supervisePreparedPlan(
	ctx context.Context, command *runnerpb.RunnerCommand, target *TargetClient, preparer *PlanPreparer,
) (State, string, []httpSample) {
	payload, err := proto.Marshal(command)
	if err != nil {
		return Failed, "", nil
	}
	config := formalWorkerInput{Command: payload, Python: preparer.python}
	for endpoint := range target.allowed {
		config.Endpoints = append(config.Endpoints, endpoint)
	}

	// Both ends must be close-on-exec before another workload can inherit them.
	syscall.ForkLock.RLock()
	fds, err := syscall.Socketpair(syscall.AF_UNIX, syscall.SOCK_STREAM, 0)
	if err == nil {
		syscall.CloseOnExec(fds[0])
		syscall.CloseOnExec(fds[1])
	}
	syscall.ForkLock.RUnlock()
	if err != nil {
		return Failed, "", nil
	}
	parent := os.NewFile(uintptr(fds[0]), "formal-parent")
	child := os.NewFile(uintptr(fds[1]), "formal-worker")
	defer child.Close()
	channel, err := net.FileConn(parent)
	parent.Close()
	if err != nil {
		return Failed, "", nil
	}
	defer channel.Close()
	cmd := exec.Command(e.supervisorPath, e.supervisorPath, "formal-worker")
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	cmd.Stdin = child
	watch, err := startSupervised(cmd, command.GetLease().GetExpiresAt().AsTime())
	if err != nil {
		return Failed, "", nil
	}
	child.Close()
	stop := context.AfterFunc(ctx, func() { watch.lifeline.Close() })
	defer stop()
	// Reap independently of the control exchange. If the supervisor dies
	// unexpectedly, its worker may still own the socket and the target connection.
	finished := make(chan int, 1)
	go func() {
		_ = cmd.Wait()
		killGroup(cmd.Process.Pid, syscall.SIGKILL)
		finished <- watch.exitCode()
	}()
	var samples []httpSample
	err = serveFormalWorker(ctx, channel, config, target, &samples)
	watch.lifeline.Close()
	code := <-finished
	switch {
	case code == supervisor.ExpiredExitCode:
		return Expired, "", samples
	case code == 0 && err == io.EOF:
		return Completed, command.GetDatasetInput().GetReadPolicy().GetExhaustion(), samples
	default:
		return Failed, "", samples
	}
}
