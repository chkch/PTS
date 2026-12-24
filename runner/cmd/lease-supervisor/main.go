package main

import (
	"fmt"
	"os"

	native "github.com/chkch/PTS/runner"

	"github.com/chkch/PTS/runner/internal/supervisor"
)

func main() {
	if len(os.Args) == 2 && os.Args[1] == "serial-runtime-profile" {
		fmt.Println(native.SerialRuntimeProfile)
		return
	}
	if len(os.Args) == 2 && os.Args[1] == "serial-worker" {
		os.Exit(native.RunSerialWorker(os.Stdin))
	}
	if len(os.Args) == 2 && os.Args[1] == "formal-worker" {
		os.Exit(native.RunFormalWorker(os.Stdin))
	}
	os.Exit(supervisor.Run(os.Args[1:]))
}
