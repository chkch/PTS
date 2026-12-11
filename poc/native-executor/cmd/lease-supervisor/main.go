package main

import (
	"os"

	"github.com/chkch/PTS/poc/native-executor/internal/supervisor"
)

func main() {
	os.Exit(supervisor.Run(os.Args[1:]))
}
