package nativeexecutor

import (
	"context"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"testing"
)

func TestSerialRuntimeProfileRequiresMatchingInstalledComponents(t *testing.T) {
	python := os.Getenv("PTS_TEST_RECEIPT_PYTHON")
	if python == "" {
		t.Skip("installed platform Python required")
	}
	binary := filepath.Join(t.TempDir(), "lease-supervisor")
	if output, err := exec.Command(filepath.Join(runtime.GOROOT(), "bin", "go"), "build", "-o", binary, "./cmd/lease-supervisor").CombinedOutput(); err != nil {
		t.Fatalf("build supervisor %v %s", err, output)
	}
	for _, mode := range []string{"matched", "stale-python", "stale-supervisor", "oversized", "cancelled"} {
		t.Run(mode, func(t *testing.T) {
			local, err := NewSupervised(t.TempDir(), binary)
			if err != nil {
				t.Fatal(err)
			}
			defer local.Close(context.Background())
			preparer, _ := NewPlanPreparer(python)
			if mode == "stale-python" || mode == "oversized" {
				path := filepath.Join(t.TempDir(), "private-python")
				script := "#!/bin/sh\nprintf '%s\\n' obsolete-profile\n"
				if mode == "oversized" {
					script = "#!/bin/sh\nprintf '%02048d' 0\n"
				}
				if err := os.WriteFile(path, []byte(script), 0700); err != nil {
					t.Fatal(err)
				}
				preparer, _ = NewPlanPreparer(path)
			}
			if mode == "stale-supervisor" {
				local.supervisorPath = "/bin/true"
			}
			ctx, cancel := context.WithCancel(context.Background())
			defer cancel()
			if mode == "cancelled" {
				cancel()
			}
			err = checkSerialRuntime(ctx, local, preparer)
			if (err == nil) != (mode == "matched") {
				t.Fatalf("profile gate %s returned %v", mode, err)
			}
			entries, err := os.ReadDir(local.Root())
			if err != nil || len(entries) != 0 {
				t.Fatal("profile probe created an execution claim")
			}
		})
	}
}
