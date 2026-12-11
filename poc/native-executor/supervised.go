package nativeexecutor

import (
	"encoding/binary"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"syscall"
	"time"

	"github.com/chkch/PTS/poc/native-executor/internal/supervisor"
)

type supervisedProcess struct {
	lifeline *os.File
	report   *os.File
}

// NewSupervised enables process-group cleanup if the Runner itself exits abruptly.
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

	ready := false
	defer func() {
		if !ready {
			lifeline.Close()
			report.Close()
		}
	}()
	startupTimeout := time.Now().Add(2 * time.Second)
	if deadline.Before(startupTimeout) {
		startupTimeout = deadline
	}
	if err := report.SetReadDeadline(startupTimeout); err != nil {
		return nil, err
	}
	cmd.ExtraFiles = []*os.File{childLife, childReport}
	if err := cmd.Start(); err != nil {
		return nil, err
	}
	// Only the supervisor may retain these ends once it starts.
	childLife.Close()
	childReport.Close()

	var started [1]byte
	_, err = io.ReadFull(report, started[:])
	if err != nil || started[0] != supervisor.Started {
		killGroup(cmd.Process.Pid, syscall.SIGKILL)
		_ = cmd.Wait()
		return nil, ErrStart
	}
	ready = true
	return &supervisedProcess{lifeline: lifeline, report: report}, nil
}

func (s *supervisedProcess) exitCode() int {
	defer s.lifeline.Close()
	defer s.report.Close()
	if err := s.report.SetReadDeadline(time.Now().Add(time.Second)); err != nil {
		return -1
	}
	var code int32
	if err := binary.Read(s.report, binary.BigEndian, &code); err != nil {
		return -1
	}
	return int(code)
}
