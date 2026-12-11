package nativeexecutor

import (
	"encoding/binary"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"syscall"
	"time"

	"github.com/chkch/PTS/poc/native-executor/internal/supervisor"
)

type supervisedProcess struct {
	lifeline *os.File
	report   *os.File
	renewals *os.File
	anchor   time.Time
}

// NewSupervised gives a separate process ownership of the workload group and its TTL.
func NewSupervised(root, supervisorPath string) (*Executor, error) {
	if !filepath.IsAbs(supervisorPath) {
		return nil, ErrInvalid
	}
	info, err := os.Stat(supervisorPath)
	if err != nil || !info.Mode().IsRegular() || info.Mode().Perm()&0111 == 0 {
		return nil, ErrInvalid
	}
	executor, err := New(root)
	if err != nil {
		return nil, err
	}
	executor.supervisorPath = supervisorPath
	return executor, nil
}

func startSupervised(cmd *exec.Cmd, deadline time.Time) (*supervisedProcess, error) {
	childLife, lifeline, err := os.Pipe()
	if err != nil {
		return nil, err
	}
	defer childLife.Close()

	report, childReport, err := os.Pipe()
	if err != nil {
		lifeline.Close()
		return nil, err
	}
	defer childReport.Close()

	renewals, childRenewals, err := os.Pipe()
	if err != nil {
		lifeline.Close()
		report.Close()
		return nil, err
	}
	defer childRenewals.Close()

	ready := false
	defer func() {
		if !ready {
			lifeline.Close()
			report.Close()
			renewals.Close()
		}
	}()
	startupTimeout := time.Now().Add(2 * time.Second)
	if deadline.Before(startupTimeout) {
		startupTimeout = deadline
	}
	if err := report.SetReadDeadline(startupTimeout); err != nil {
		return nil, err
	}
	cmd.Args = append([]string{cmd.Args[0], strconv.FormatInt(deadline.UnixNano(), 10)}, cmd.Args[1:]...)
	cmd.ExtraFiles = []*os.File{childLife, childReport, childRenewals}
	if err := cmd.Start(); err != nil {
		return nil, err
	}
	// Only the supervisor may retain these ends once it starts.
	childLife.Close()
	childReport.Close()
	childRenewals.Close()

	var started [1]byte
	_, err = io.ReadFull(report, started[:])
	if err != nil || started[0] != supervisor.Started {
		killGroup(cmd.Process.Pid, syscall.SIGKILL)
		_ = cmd.Wait()
		return nil, ErrStart
	}
	ready = true
	return &supervisedProcess{lifeline: lifeline, report: report, renewals: renewals, anchor: deadline}, nil
}

// renew is serialized with other renewals and pipe cleanup by the run mutex.
func (s *supervisedProcess) renew(previous, deadline time.Time) error {
	limit := time.Now().Add(time.Second)
	if previous.Before(limit) {
		limit = previous
	}
	if err := s.lifeline.SetWriteDeadline(limit); err != nil {
		return err
	}
	if err := s.renewals.SetReadDeadline(limit); err != nil {
		return err
	}
	// Project monotonic deadlines from the startup reference when both times
	// have a monotonic reading. Gateway timestamps use the shared wall clock.
	wireDeadline := s.anchor.UnixNano() + deadline.Sub(s.anchor).Nanoseconds()
	if err := binary.Write(s.lifeline, binary.BigEndian, wireDeadline); err != nil {
		return err
	}
	var ack [1]byte
	if _, err := io.ReadFull(s.renewals, ack[:]); err != nil {
		return err
	}
	if ack[0] != supervisor.Renewed {
		return ErrTerminal
	}
	return nil
}

func (s *supervisedProcess) exitCode() int {
	defer s.lifeline.Close()
	defer s.report.Close()
	defer s.renewals.Close()
	if err := s.report.SetReadDeadline(time.Now().Add(time.Second)); err != nil {
		return -1
	}
	var code int32
	if err := binary.Read(s.report, binary.BigEndian, &code); err != nil {
		return -1
	}
	return int(code)
}
