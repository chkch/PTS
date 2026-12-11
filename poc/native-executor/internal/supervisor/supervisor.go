// Package supervisor owns a private POSIX process group for one trusted workload.
package supervisor

import (
	"encoding/binary"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"syscall"
	"time"
)

const (
	StopGrace = 120 * time.Millisecond
	Started   = byte(1)
)

// Run starts a workload with the lifeline and report pipes supplied as fds 3 and 4.
func Run(args []string) int {
	group, err := syscall.Getpgid(0)
	if err != nil || group != os.Getpid() || len(args) == 0 || !filepath.IsAbs(args[0]) {
		return 1
	}

	lifeline := os.NewFile(3, "runner-lifeline")
	report := os.NewFile(4, "runner-report")
	defer lifeline.Close()
	defer report.Close()
	for _, pipe := range []*os.File{lifeline, report} {
		info, err := pipe.Stat()
		if err != nil || info.Mode()&os.ModeNamedPipe == 0 {
			return 1
		}
		syscall.CloseOnExec(int(pipe.Fd()))
	}

	stopping := make(chan os.Signal, 1)
	signal.Notify(stopping, syscall.SIGTERM)
	defer signal.Stop(stopping)
	disconnected := make(chan struct{})
	go func() {
		var unused [1]byte
		_, _ = lifeline.Read(unused[:])
		close(disconnected)
	}()

	workload := exec.Command(args[0], args[1:]...)
	if err := workload.Start(); err != nil {
		return 1
	}

	finished := make(chan int32, 1)
	go func() {
		_ = workload.Wait()
		finished <- int32(workload.ProcessState.ExitCode())
	}()

	if _, err := report.Write([]byte{Started}); err == nil {
		select {
		case code := <-finished:
			_ = binary.Write(report, binary.BigEndian, code)
			// Stop group members before exiting, even if the Runner has died.
			_ = syscall.Kill(-group, syscall.SIGKILL)
			return 1
		case <-disconnected:
		case <-stopping:
		}
	}
	_ = syscall.Kill(-group, syscall.SIGTERM)
	time.Sleep(StopGrace)
	_ = syscall.Kill(-group, syscall.SIGKILL)
	return 1
}
