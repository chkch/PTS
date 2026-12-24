package nativeexecutor

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"os/exec"
	"time"

	"github.com/chkch/PTS/runner/runnerpb"
	"google.golang.org/protobuf/encoding/protojson"
)

const maxSerialInputBytes = 2 * 1024 * 1024

type serialInputRow struct {
	RowIndex       int64           `json:"row_index"`
	SourceRowIndex int64           `json:"source_row_index"`
	Data           json.RawMessage `json:"data"`
}

func (r serialInputRow) String() string   { return fmt.Sprintf("serial input row %d", r.RowIndex) }
func (r serialInputRow) GoString() string { return r.String() }

func (p *PlanPreparer) prepareSerialInput(ctx context.Context, command *runnerpb.RunnerCommand) ([]serialInputRow, error) {
	if p == nil || p.python == "" || command.GetSerialPlan() == nil || command.GetFormalPlan() != nil ||
		!datasetDigest.MatchString(command.GetSerialPlan().GetPlanSha256()) || len(command.GetSerialPlan().GetPlanJson()) > maxPlanBytes {
		return nil, ErrInvalid
	}
	var rows []serialInputRow
	err := handleDatasetCommand(ctx, command, func(bounded context.Context, command *runnerpb.RunnerCommand) error {
		if command.GetDatasetInput().GetEndRow()-command.GetDatasetInput().GetStartRow() > maxPlanRows {
			return ErrInvalid
		}
		payload, err := protojson.Marshal(command)
		if err != nil || len(payload) > maxSerialInputBytes {
			return errPreparePlan
		}
		process := exec.CommandContext(bounded, p.python, "-I", "-m", "pts_platform.datasets.serial_input")
		process.Stdin = bytes.NewReader(payload)
		process.Stderr = io.Discard
		process.WaitDelay = time.Second
		pipe, err := process.StdoutPipe()
		if err != nil {
			return errPreparePlan
		}
		if process.Start() != nil {
			pipe.Close()
			return errPreparePlan
		}
		output, readErr := io.ReadAll(io.LimitReader(pipe, maxSerialInputBytes+1))
		if readErr != nil || len(output) > maxSerialInputBytes {
			_ = process.Process.Kill()
		}
		waitErr := process.Wait()
		if bounded.Err() != nil {
			return bounded.Err()
		}
		if readErr != nil || waitErr != nil || len(output) > maxSerialInputBytes {
			return errPreparePlan
		}
		rows, err = decodeSerialInput(command.GetDatasetInput(), output)
		return err
	})
	return rows, err
}

func decodeSerialInput(input *runnerpb.DatasetInput, payload []byte) ([]serialInputRow, error) {
	fields, err := snapshotObject(payload)
	if err != nil || len(fields) != 1 || fields["rows"] == nil {
		return nil, errPreparePlan
	}
	var rows []serialInputRow
	decoder := json.NewDecoder(bytes.NewReader(fields["rows"]))
	decoder.DisallowUnknownFields()
	if decoder.Decode(&rows) != nil || len(rows) < 1 || len(rows) > maxPlanRows || int64(len(rows)) != input.GetEndRow()-input.GetStartRow() {
		return nil, errPreparePlan
	}
	var rawRows []json.RawMessage
	if json.Unmarshal(fields["rows"], &rawRows) != nil {
		return nil, errPreparePlan
	}
	seen := map[int64]bool{}
	for i, row := range rows {
		keys, err := snapshotObject(rawRows[i])
		if err != nil || len(keys) != 3 || keys["row_index"] == nil || keys["source_row_index"] == nil || keys["data"] == nil || bytes.Equal(bytes.TrimSpace(keys["row_index"]), []byte("null")) || bytes.Equal(bytes.TrimSpace(keys["source_row_index"]), []byte("null")) {
			return nil, errPreparePlan
		}
		if row.RowIndex != input.GetStartRow()+int64(i) || row.SourceRowIndex < input.GetStartRow() || row.SourceRowIndex >= input.GetEndRow() || seen[row.SourceRowIndex] || len(row.Data) > 64*1024 {
			return nil, errPreparePlan
		}
		if _, err := snapshotObject(row.Data); err != nil {
			return nil, errPreparePlan
		}
		if input.GetReadPolicy().GetOrder() == "sequential" && row.SourceRowIndex != row.RowIndex {
			return nil, errPreparePlan
		}
		seen[row.SourceRowIndex] = true
	}
	return rows, nil
}
