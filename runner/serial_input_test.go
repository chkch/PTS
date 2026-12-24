package nativeexecutor

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/chkch/PTS/runner/runnerpb"
)

func TestSerialInputDecodesExactPositionsAndRedactsValues(t *testing.T) {
	input := &runnerpb.DatasetInput{StartRow: 2, EndRow: 4, ReadPolicy: &runnerpb.DatasetReadPolicy{Order: "random"}}
	valid := `{"rows":[{"row_index":2,"source_row_index":3,"data":{"account":"private-row"}},{"row_index":3,"source_row_index":2,"data":{"account":"other"}}]}`
	rows, err := decodeSerialInput(input, []byte(valid))
	if err != nil || len(rows) != 2 {
		t.Fatal(err)
	}
	if strings.Contains(fmt.Sprintf("%v %#v", rows, rows), "private-row") {
		t.Fatal("formatted row values leaked")
	}
	cases := map[string]string{
		"position":           strings.Replace(valid, `"row_index":2`, `"row_index":3`, 1),
		"source":             strings.Replace(valid, `"source_row_index":3`, `"source_row_index":4`, 1),
		"duplicate-source":   strings.Replace(valid, `"source_row_index":2`, `"source_row_index":3`, 1),
		"missing-position":   strings.Replace(valid, `"row_index":2,`, "", 1),
		"extra-field":        strings.Replace(valid, `"row_index":2`, `"extra":1,"row_index":2`, 1),
		"duplicate-position": strings.Replace(valid, `"row_index":2`, `"row_index":2,"row_index":2`, 1),
		"data-array":         strings.Replace(valid, `{"account":"other"}`, `[]`, 1),
		"data-limit":         strings.Replace(valid, "private-row", strings.Repeat("a", 64*1024), 1),
		"extra-root":         strings.Replace(valid, `{"rows":`, `{"extra":1,"rows":`, 1),
	}
	for name, value := range cases {
		t.Run(name, func(t *testing.T) {
			if _, err := decodeSerialInput(input, []byte(value)); err == nil {
				t.Fatal("invalid input accepted")
			}
		})
	}
	input.ReadPolicy.Order = "sequential"
	if _, err := decodeSerialInput(input, []byte(valid)); err == nil {
		t.Fatal("random physical indices accepted as sequential")
	}
}

func TestSerialInputPrivateProcessIsBoundedAndUsesIsolatedInterpreter(t *testing.T) {
	python, err := exec.LookPath("python3")
	if err != nil {
		t.Skip("python required")
	}
	for _, mode := range []string{"success", "overflow", "failure", "cancel"} {
		t.Run(mode, func(t *testing.T) {
			script := "#!" + python + "\nimport sys,time\nassert sys.argv[1:]==['-I','-m','pts_platform.datasets.serial_input']\nsys.stdin.read()\n"
			switch mode {
			case "success":
				script += `sys.stdout.write('{"rows":[{"row_index":0,"source_row_index":0,"data":{}}]}')` + "\n"
			case "overflow":
				script += "sys.stdout.write('a'*(2*1024*1024+1))\n"
			case "failure":
				script += "sys.stderr.write('private-parameter-or-dsn')\nsys.exit(1)\n"
			case "cancel":
				script += "time.sleep(10)\n"
			}
			path := filepath.Join(t.TempDir(), "private-interpreter")
			if err := os.WriteFile(path, []byte(script), 0700); err != nil {
				t.Fatal(err)
			}
			preparer, _ := NewPlanPreparer(path)
			command := publishedReceiptCommand()
			command.FormalPlan = nil
			command.SerialPlan = &runnerpb.SerialFormalPlan{PlanSha256: strings.Repeat("a", 64), PlanJson: json.RawMessage(`{}`)}
			limit := 3 * time.Second
			if mode == "cancel" {
				limit = 100 * time.Millisecond
			}
			ctx, cancel := context.WithTimeout(context.Background(), limit)
			defer cancel()
			rows, err := preparer.prepareSerialInput(ctx, command)
			if mode == "success" {
				if err != nil || len(rows) != 1 {
					t.Fatalf("rows=%d err=%v", len(rows), err)
				}
			} else if err == nil || strings.Contains(err.Error(), "private-") {
				t.Fatalf("bad process result %v", err)
			}
		})
	}
}

func TestSerialInputRejectsNullPositionAtZero(t *testing.T) {
	input := &runnerpb.DatasetInput{StartRow: 0, EndRow: 1, ReadPolicy: &runnerpb.DatasetReadPolicy{Order: "sequential"}}
	for _, payload := range []string{
		`{"rows":[{"row_index":null,"source_row_index":0,"data":{}}]}`,
		`{"rows":[{"row_index":0,"source_row_index":null,"data":{}}]}`,
	} {
		if _, err := decodeSerialInput(input, []byte(payload)); err == nil {
			t.Fatal("null position accepted as explicit zero")
		}
	}
}
