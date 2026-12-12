// Package nativeexecutor is a local trusted-process prototype, not a tenant sandbox.
package nativeexecutor

import (
	"context"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"strings"
	"sync"
	"syscall"
	"time"

	"github.com/chkch/PTS/poc/native-executor/internal/supervisor"
)

var (
	ErrInvalid     = errors.New("EXECUTOR_SPEC_INVALID")
	ErrConflict    = errors.New("RUN_ID_CONFLICT")
	ErrNotFound    = errors.New("RUN_NOT_FOUND")
	ErrStale       = errors.New("FENCING_OR_REVISION_STALE")
	ErrTerminal    = errors.New("RUN_TERMINAL")
	ErrUnsupported = errors.New("EXECUTOR_FEATURE_UNSUPPORTED")
	ErrStart       = errors.New("PROCESS_START_FAILED")
)

type State string

const (
	Prepared  State = "PREPARED"
	Running   State = "RUNNING"
	Completed State = "COMPLETED"
	Failed    State = "FAILED"
	Stopped   State = "STOPPED"
	Expired   State = "EXPIRED"
)

type Spec struct {
	RunID         string
	Executable    string
	Args          []string
	LeaseDeadline time.Time
	FencingToken  uint64
	Revision      uint64
}

type Status struct {
	RunID             string
	State             State
	FencingToken      uint64
	Revision          uint64
	LeaseDeadline     time.Time
	ExitCode          int
	DatasetExhaustion string
}

type run struct {
	mu         sync.Mutex
	spec       Spec
	status     Status
	cmd        *exec.Cmd
	watch      *supervisedProcess
	dataset    *DatasetReader
	input      *os.File
	inputDone  <-chan datasetDelivery
	cancelPlan context.CancelFunc
	wake       chan struct{}
	done       chan struct{}
}

type Executor struct {
	root           string
	supervisorPath string
	mu             sync.Mutex
	runs           map[string]*run
	closed         bool
}

var runIDPattern = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$`)

func New(root string) (*Executor, error) {
	if runtime.GOOS != "linux" && runtime.GOOS != "darwin" {
		return nil, ErrUnsupported
	}
	if !filepath.IsAbs(root) {
		return nil, ErrInvalid
	}
	if err := os.MkdirAll(root, 0700); err != nil {
		return nil, err
	}
	info, err := os.Lstat(root)
	if err != nil {
		return nil, err
	}
	if !info.IsDir() || info.Mode()&os.ModeSymlink != 0 {
		return nil, ErrInvalid
	}
	if err := os.Chmod(root, 0700); err != nil {
		return nil, err
	}
	return &Executor{root: root, runs: make(map[string]*run)}, nil
}

func (e *Executor) Root() string { return e.root }

func validSpec(s Spec) bool {
	return runIDPattern.MatchString(s.RunID) && s.FencingToken > 0 &&
		time.Until(s.LeaseDeadline) > 0 && time.Until(s.LeaseDeadline) <= 30*time.Second &&
		validExecutable(s.Executable, s.Args)
}

func validExecutable(executable string, args []string) bool {
	if !filepath.IsAbs(executable) || len(args) > 128 {
		return false
	}
	info, err := os.Stat(executable)
	if err != nil || !info.Mode().IsRegular() || info.Mode().Perm()&0111 == 0 {
		return false
	}
	total := 0
	for _, arg := range args {
		if strings.ContainsRune(arg, 0) || len(arg) > 4096 {
			return false
		}
		total += len(arg)
	}
	return total <= 65536
}

func (e *Executor) Prepare(s Spec) error {
	if s.Revision == 0 {
		return ErrInvalid
	}
	return e.prepare(s, nil)
}

func (e *Executor) prepare(s Spec, dataset *DatasetReader) error {
	if !validSpec(s) {
		return ErrInvalid
	}
	e.mu.Lock()
	defer e.mu.Unlock()
	if e.closed {
		return ErrTerminal
	}
	if _, exists := e.runs[s.RunID]; exists {
		return ErrConflict
	}
	workdir := filepath.Join(e.root, s.RunID)
	if err := os.Mkdir(workdir, 0700); err != nil {
		if os.IsExist(err) {
			return ErrConflict
		}
		return err
	}
	s.Args = append([]string(nil), s.Args...)
	r := &run{spec: s, dataset: dataset, status: Status{RunID: s.RunID, State: Prepared,
		FencingToken: s.FencingToken, Revision: s.Revision, LeaseDeadline: s.LeaseDeadline,
		ExitCode: -1}, wake: make(chan struct{}, 1), done: make(chan struct{})}
	e.runs[s.RunID] = r
	return nil
}

func (e *Executor) lookup(id string) (*run, error) {
	e.mu.Lock()
	defer e.mu.Unlock()
	r, ok := e.runs[id]
	if !ok {
		return nil, ErrNotFound
	}
	return r, nil
}

func minimalEnv() []string {
	result := []string{"K6_NO_USAGE_REPORT=true", "NO_PROXY=*"}
	for _, key := range []string{"PATH", "LANG", "LC_ALL", "SYSTEMROOT"} {
		if value, ok := os.LookupEnv(key); ok {
			result = append(result, key+"="+value)
		}
	}
	return result
}

func (e *Executor) Start(id string, token uint64) error {
	r, err := e.lookup(id)
	if err != nil {
		return err
	}
	r.mu.Lock()
	defer r.mu.Unlock()
	if token != r.status.FencingToken {
		return ErrStale
	}
	if r.status.State != Prepared {
		return ErrTerminal
	}
	if !time.Now().Before(r.status.LeaseDeadline) {
		r.status.State = Expired
		close(r.done)
		return ErrTerminal
	}
	executable, args := r.spec.Executable, r.spec.Args
	if e.supervisorPath != "" {
		args = append([]string{executable}, args...)
		executable = e.supervisorPath
	}
	cmd := exec.Command(executable, args...)
	cmd.Dir = filepath.Join(e.root, id)
	cmd.Env = minimalEnv()
	cmd.Stdin = nil
	cmd.Stdout = nil
	cmd.Stderr = nil
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	var input *os.File
	if r.dataset != nil {
		var readEnd *os.File
		readEnd, input, err = os.Pipe()
		if err != nil {
			r.status.State = Failed
			close(r.done)
			return ErrStart
		}
		defer readEnd.Close()
		cmd.Stdin = readEnd
	}
	var watch *supervisedProcess
	if e.supervisorPath == "" {
		err = cmd.Start()
	} else {
		watch, err = startSupervised(cmd, r.status.LeaseDeadline)
	}
	if err != nil {
		if input != nil {
			_ = input.Close()
		}
		r.status.State = Failed
		close(r.done)
		return ErrStart
	}
	r.cmd = cmd
	r.watch = watch
	r.status.State = Running
	if input != nil {
		done := make(chan datasetDelivery, 1)
		r.input, r.inputDone = input, done
		go func() {
			defer input.Close()
			done <- r.dataset.deliver(input)
		}()
	}
	go r.waitProcess()
	go r.monitor()
	return nil
}

func killGroup(pid int, sig syscall.Signal) {
	if pid > 0 {
		_ = syscall.Kill(-pid, sig)
	}
}

func (r *run) waitProcess() {
	err := r.cmd.Wait()
	// Kill any descendant left in this private group after the leader exits.
	killGroup(r.cmd.Process.Pid, syscall.SIGKILL)
	exitCode := r.cmd.ProcessState.ExitCode()
	succeeded := err == nil
	var delivery datasetDelivery
	if r.input != nil {
		// A workload may exit before reading the entire input. Unblock any
		// pending write before reporting local termination.
		_ = r.input.Close()
		delivery = <-r.inputDone
	}
	r.mu.Lock()
	if r.watch != nil {
		exitCode = r.watch.exitCode()
		succeeded = exitCode == 0
	}
	if r.status.State == Running {
		switch {
		case exitCode == supervisor.ExpiredExitCode || errors.Is(delivery.err, context.DeadlineExceeded):
			r.status.State = Expired
		case succeeded && delivery.err == nil:
			r.status.State = Completed
			r.status.DatasetExhaustion = delivery.exhaustion
		default:
			r.status.State = Failed
		}
	}
	if exitCode == supervisor.ExpiredExitCode {
		exitCode = -1
	}
	r.status.ExitCode = exitCode
	close(r.done)
	r.mu.Unlock()
}

func (r *run) terminate() {
	pid := r.cmd.Process.Pid
	killGroup(pid, syscall.SIGTERM)
	select {
	case <-r.done:
		return
	case <-time.After(supervisor.StopGrace):
	}
	killGroup(pid, syscall.SIGKILL)
}

func (r *run) monitor() {
	for {
		r.mu.Lock()
		if r.status.State != Running {
			r.mu.Unlock()
			return
		}
		deadline := r.status.LeaseDeadline
		r.mu.Unlock()
		timer := time.NewTimer(time.Until(deadline))
		select {
		case <-r.done:
			timer.Stop()
			return
		case <-r.wake:
			timer.Stop()
			continue
		case <-timer.C:
		}
		r.mu.Lock()
		if r.status.State == Running && !time.Now().Before(r.status.LeaseDeadline) {
			r.status.State = Expired
			r.mu.Unlock()
			// Graceful stop is for explicit requests. At the lease deadline
			// the workload no longer has permission to run.
			killGroup(r.cmd.Process.Pid, syscall.SIGKILL)
			return
		}
		r.mu.Unlock()
	}
}

func (e *Executor) RenewLease(id string, token, revision uint64, deadline time.Time) error {
	r, err := e.lookup(id)
	if err != nil {
		return err
	}
	r.mu.Lock()
	defer r.mu.Unlock()
	if token != r.status.FencingToken || revision <= r.status.Revision {
		return ErrStale
	}
	if r.cancelPlan != nil {
		return ErrUnsupported
	}
	if r.status.State != Running || !time.Now().Before(r.status.LeaseDeadline) {
		return ErrTerminal
	}
	if time.Until(deadline) <= 0 || time.Until(deadline) > 30*time.Second ||
		!deadline.After(r.status.LeaseDeadline) {
		return ErrInvalid
	}
	if r.watch != nil {
		if err := r.watch.renew(r.status.LeaseDeadline, deadline); err != nil {
			// If the ACK was lost, the supervisor may have installed the update.
			// Closing the pipe forces it to stop independently.
			_ = r.watch.lifeline.Close()
			return ErrTerminal
		}
	}
	r.status.Revision = revision
	r.status.LeaseDeadline = deadline
	select {
	case r.wake <- struct{}{}:
	default:
	}
	return nil
}

func (e *Executor) Stop(ctx context.Context, id string, token uint64) error {
	r, err := e.lookup(id)
	if err != nil {
		return err
	}
	r.mu.Lock()
	if token != r.status.FencingToken {
		r.mu.Unlock()
		return ErrStale
	}
	switch r.status.State {
	case Prepared:
		r.status.State = Stopped
		close(r.done)
		r.mu.Unlock()
		return nil
	case Running:
		r.status.State = Stopped
		if r.cancelPlan != nil {
			r.cancelPlan()
		} else {
			go r.terminate()
		}
	case Completed, Failed, Stopped, Expired:
	default:
		r.mu.Unlock()
		return ErrTerminal
	}
	r.mu.Unlock()
	select {
	case <-r.done:
		return nil
	case <-ctx.Done():
		return ctx.Err()
	}
}

func (e *Executor) Status(id string) (Status, error) {
	r, err := e.lookup(id)
	if err != nil {
		return Status{}, err
	}
	r.mu.Lock()
	defer r.mu.Unlock()
	return r.status, nil
}

func (e *Executor) Wait(ctx context.Context, id string) (Status, error) {
	r, err := e.lookup(id)
	if err != nil {
		return Status{}, err
	}
	select {
	case <-r.done:
		return e.Status(id)
	case <-ctx.Done():
		return Status{}, ctx.Err()
	}
}

func (e *Executor) UpdateWorkload(_ string, _, _ uint64) error { return ErrUnsupported }

func (e *Executor) Close(ctx context.Context) error {
	e.mu.Lock()
	e.closed = true
	items := make(map[string]uint64, len(e.runs))
	for id, r := range e.runs {
		items[id] = r.status.FencingToken
	}
	e.mu.Unlock()
	var first error
	for id, token := range items {
		if err := e.Stop(ctx, id, token); err != nil {
			if first == nil {
				first = err
			}
		}
	}
	return first
}
