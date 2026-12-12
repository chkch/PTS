// Package supervisor owns a private POSIX process group for one trusted workload.
package supervisor

import (
	"encoding/binary"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"strconv"
	"syscall"
	"time"
)

const (
	StopGrace       = 120 * time.Millisecond
	Started         = byte(1)
	Renewed         = byte(2)
	ExpiredExitCode = -2
)

// Run takes an absolute deadline in Unix nanoseconds, then the workload command.
// Fds 3, 4 and 5 carry deadline updates, lifecycle reports and renewal ACKs.
func Run(args []string) int {
	group, err := syscall.Getpgid(0)
	if err != nil || group != os.Getpid() || len(args) < 2 || !filepath.IsAbs(args[1]) {
		return 1
	}
	initial, err := strconv.ParseInt(args[0], 10, 64)
	if err != nil {
		return 1
	}
	// Use one wall-clock sample to translate this lease's deadlines to the
	// supervisor's monotonic clock. Later wall-clock changes cannot shift them.
	anchor := time.Now()
	deadline := anchor.Add(time.Unix(0, initial).Sub(anchor))
	if !time.Now().Before(deadline) {
		return 1
	}

	lifeline := os.NewFile(3, "runner-lifeline")
	report := os.NewFile(4, "runner-report")
	renewals := os.NewFile(5, "runner-renewals")
	for _, pipe := range []*os.File{lifeline, report, renewals} {
		defer pipe.Close()
		info, err := pipe.Stat()
		if err != nil || info.Mode()&os.ModeNamedPipe == 0 {
			return 1
		}
		syscall.CloseOnExec(int(pipe.Fd()))
	}

	stopping := make(chan os.Signal, 1)
	signal.Notify(stopping, syscall.SIGTERM)
	defer signal.Stop(stopping)
	updates := make(chan int64)
	go func() {
		defer close(updates)
		for {
			var deadline int64
			if err := binary.Read(lifeline, binary.BigEndian, &deadline); err != nil {
				return
			}
			updates <- deadline
		}
	}()
	if !time.Now().Before(deadline) {
		return 1
	}
	timer := time.NewTimer(time.Until(deadline))
	defer timer.Stop()

	workload := exec.Command(args[1], args[2:]...)
	workload.Stdin = os.Stdin
	if err := workload.Start(); err != nil {
		return 1
	}

	finished := make(chan int32, 1)
	go func() {
		_ = workload.Wait()
		finished <- int32(workload.ProcessState.ExitCode())
	}()

	code := supervise(report, renewals, updates, finished, stopping, anchor, deadline, timer, group)
	_ = binary.Write(report, binary.BigEndian, code)
	// Kill group members, including the supervisor itself, before Runner Wait returns.
	_ = syscall.Kill(-group, syscall.SIGKILL)
	return 1
}

func supervise(
	report, renewals *os.File, updates <-chan int64, finished <-chan int32,
	stopping <-chan os.Signal, anchor, deadline time.Time, timer *time.Timer, group int,
) int32 {
	if _, err := report.Write([]byte{Started}); err != nil {
		return stopGroup(group, deadline)
	}
	for {
		select {
		case <-timer.C:
			return ExpiredExitCode
		case code := <-finished:
			return code
		case <-stopping:
			return stopGroup(group, deadline)
		case update, open := <-updates:
			if !open {
				return stopGroup(group, deadline)
			}
			now := time.Now()
			if !now.Before(deadline) {
				return ExpiredExitCode
			}
			next := anchor.Add(time.Unix(0, update).Sub(anchor))
			if !next.After(deadline) || next.Sub(now) > 30*time.Second {
				return stopGroup(group, deadline)
			}
			deadline = next
			timer.Reset(time.Until(deadline))
			if _, err := renewals.Write([]byte{Renewed}); err != nil {
				return stopGroup(group, deadline)
			}
		}
	}
}

func stopGroup(group int, deadline time.Time) int32 {
	remaining := time.Until(deadline)
	if remaining <= 0 {
		return ExpiredExitCode
	}
	_ = syscall.Kill(-group, syscall.SIGTERM)
	time.Sleep(min(StopGrace, time.Until(deadline)))
	if !time.Now().Before(deadline) {
		return ExpiredExitCode
	}
	return -1
}
