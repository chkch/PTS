package main

import (
	"os"

	native "github.com/chkch/PTS/poc/native-executor"

	"github.com/chkch/PTS/poc/native-executor/internal/supervisor"
)

func main() {
	if len(os.Args) == 2 && os.Args[1] == "formal-worker" {
		os.Exit(native.RunFormalWorker(os.Stdin))
	}
	os.Exit(supervisor.Run(os.Args[1:]))
}
