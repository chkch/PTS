package nativeexecutor

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"

	"github.com/chkch/PTS/runner/runnerpb"
)

func serialClaimFixture() *runnerpb.RunnerCommand {
	command := publishedReceiptCommand()
	command.FormalPlan = nil
	command.SerialPlan = &runnerpb.SerialFormalPlan{PlanSha256: strings.Repeat("a", 64), PlanJson: []byte(`{"unused":"private-value-must-not-persist"}`)}
	return command
}

func TestSerialClaimHasOneConcurrentWinnerAndSurvivesReopeningExecutor(t *testing.T) {
	root := t.TempDir()
	command := serialClaimFixture()
	var group sync.WaitGroup
	results := make(chan error, 8)
	for range 8 {
		group.Go(func() { results <- claimSerialCommand(context.Background(), root, command) })
	}
	group.Wait()
	close(results)
	successes := 0
	for err := range results {
		if err == nil {
			successes++
		} else if !errors.Is(err, ErrConflict) {
			t.Fatal(err)
		}
	}
	if successes != 1 {
		t.Fatalf("claim winners=%d", successes)
	}
	marker := filepath.Join(root, ".serial-19")
	data, err := os.ReadFile(filepath.Join(marker, "identity.json"))
	if err != nil {
		t.Fatal(err)
	}
	if strings.Contains(string(data), "private-value") || !strings.Contains(string(data), command.GetSerialPlan().GetPlanSha256()) {
		t.Fatal("claim persisted wrong identity or runtime values")
	}
	for path, mode := range map[string]os.FileMode{marker: 0700, filepath.Join(marker, "identity.json"): 0600} {
		info, err := os.Stat(path)
		if err != nil || info.Mode().Perm() != mode {
			t.Fatalf("claim permissions %s %v", path, err)
		}
	}
	local, err := New(root)
	if err != nil {
		t.Fatal(err)
	}
	defer local.Close(context.Background())
	if err := claimSerialCommand(context.Background(), local.Root(), command); !errors.Is(err, ErrConflict) {
		t.Fatalf("reopened claim restarted: %v", err)
	}
	command.CommandId++
	command.SerialPlan.PlanSha256 = strings.Repeat("b", 64)
	if err := claimSerialCommand(context.Background(), root, command); !errors.Is(err, ErrConflict) {
		t.Fatalf("same fence rebound: %v", err)
	}
}

func TestSerialClaimRejectsPartialOrDamagedMarkers(t *testing.T) {
	for _, mode := range []string{"empty", "damaged", "file"} {
		t.Run(mode, func(t *testing.T) {
			root := t.TempDir()
			path := filepath.Join(root, ".serial-19")
			if mode == "file" {
				if err := os.WriteFile(path, []byte("interrupted"), 0600); err != nil {
					t.Fatal(err)
				}
			} else {
				if err := os.Mkdir(path, 0700); err != nil {
					t.Fatal(err)
				}
				if mode == "damaged" {
					if err := os.WriteFile(filepath.Join(path, "identity.json"), []byte("broken"), 0600); err != nil {
						t.Fatal(err)
					}
				}
			}
			if err := claimSerialCommand(context.Background(), root, serialClaimFixture()); !errors.Is(err, ErrConflict) {
				t.Fatalf("uncertain marker accepted: %v", err)
			}
		})
	}
}

func TestSerialClaimCancellationAndInvalidCommandsDoNotCreateMarkers(t *testing.T) {
	for _, mode := range []string{"cancel", "digest", "mixed", "count", "relative"} {
		t.Run(mode, func(t *testing.T) {
			root := t.TempDir()
			command := serialClaimFixture()
			ctx, cancel := context.WithCancel(context.Background())
			defer cancel()
			switch mode {
			case "cancel":
				cancel()
			case "digest":
				command.SerialPlan.PlanSha256 = "invalid"
			case "mixed":
				command.FormalPlan = &runnerpb.FormalPlan{}
			case "count":
				command.DatasetInput.EndRow = 21
			case "relative":
				root = "relative-root"
			}
			if err := claimSerialCommand(ctx, root, command); err == nil {
				t.Fatal("invalid claim accepted")
			}
			if filepath.IsAbs(root) {
				entries, err := os.ReadDir(root)
				if err != nil || len(entries) != 0 {
					t.Fatalf("invalid claim left files %v", err)
				}
			}
		})
	}
}
