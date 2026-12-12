package nativeexecutor

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"os/exec"
	"path/filepath"
	"sync"
	"time"

	"github.com/chkch/PTS/poc/native-executor/runnerpb"
	"google.golang.org/protobuf/encoding/protojson"
	"google.golang.org/protobuf/proto"
)

// DatasetPreparer keeps one reader per command across control-stream reconnects.
// Scope its lifetime to the executions the Runner is preparing.
type DatasetPreparer struct {
	mu      sync.Mutex
	readers map[int64]*DatasetReader
	load    func(context.Context, *runnerpb.RunnerCommand) (datasetRows, error)
}

// NewDatasetPreparer uses the local pts-platform installation and the inherited
// PTS_RUNNER_DATASET_DSN to resolve immutable PostgreSQL versions.
func NewDatasetPreparer(python string) (*DatasetPreparer, error) {
	if !filepath.IsAbs(python) {
		return nil, ErrInvalid
	}
	return &DatasetPreparer{load: func(ctx context.Context, command *runnerpb.RunnerCommand) (datasetRows, error) {
		request, err := protojson.Marshal(command)
		if err != nil {
			return datasetRows{}, errors.New("encode dataset preparation request")
		}
		return loadDatasetRows(ctx, python, request)
	}}, nil
}

func (p *DatasetPreparer) Prepare(ctx context.Context, command *runnerpb.RunnerCommand) (*DatasetReader, error) {
	if p == nil || p.load == nil {
		return nil, ErrInvalid
	}
	var reader *DatasetReader
	err := handleDatasetCommand(ctx, command, func(ctx context.Context, cmd *runnerpb.RunnerCommand) error {
		p.mu.Lock()
		defer p.mu.Unlock()
		if err := ctx.Err(); err != nil {
			return err
		}
		if cached := p.readers[cmd.GetCommandId()]; cached != nil {
			if err := cached.replay(ctx, cmd); err != nil {
				return err
			}
			reader = cached
			return nil
		}
		rows, err := p.load(ctx, cmd)
		if err != nil {
			return err
		}
		if err := rows.validate(cmd.GetDatasetInput()); err != nil {
			return err
		}
		if err := ctx.Err(); err != nil {
			return err
		}
		if p.readers == nil {
			p.readers = make(map[int64]*DatasetReader)
		}
		reader = &DatasetReader{command: proto.CloneOf(cmd), data: rows}
		p.readers[cmd.GetCommandId()] = reader
		return nil
	})
	if err != nil {
		return nil, err
	}
	return reader, nil
}

// DatasetRow contains the original zero-based row index and values in schema order.
type DatasetRow struct {
	Index  int64             `json:"index"`
	Values []json.RawMessage `json:"values"`
}

type DatasetExhausted struct {
	Action string
}

func (e *DatasetExhausted) Error() string {
	return "dataset exhausted: " + e.Action
}

type DatasetReader struct {
	mu      sync.Mutex
	command *runnerpb.RunnerCommand
	data    datasetRows
	cursor  int
}

func (r *DatasetReader) Columns() []string {
	return append([]string(nil), r.data.Columns...)
}

func (r *DatasetReader) NextRow() (DatasetRow, error) {
	r.mu.Lock()
	defer r.mu.Unlock()
	if !time.Now().Before(r.command.GetLease().GetExpiresAt().AsTime()) {
		return DatasetRow{}, context.DeadlineExceeded
	}
	if r.cursor == len(r.data.Rows) {
		return DatasetRow{}, &DatasetExhausted{Action: r.command.GetDatasetInput().GetReadPolicy().GetExhaustion()}
	}
	row := r.data.Rows[r.cursor]
	r.data.Rows[r.cursor] = DatasetRow{}
	r.cursor++
	return row, nil
}

func (r *DatasetReader) replay(ctx context.Context, command *runnerpb.RunnerCommand) error {
	r.mu.Lock()
	defer r.mu.Unlock()
	if err := ctx.Err(); err != nil {
		return err
	}
	previous, current := r.command.GetLease(), command.GetLease()
	oldExpiry, newExpiry := previous.GetExpiresAt().AsTime(), current.GetExpiresAt().AsTime()
	if previous.GetFencingToken() != current.GetFencingToken() ||
		!proto.Equal(previous.GetKey(), current.GetKey()) ||
		!proto.Equal(r.command.GetDatasetInput(), command.GetDatasetInput()) ||
		current.GetRevision() < previous.GetRevision() || newExpiry.Before(oldExpiry) ||
		(current.GetRevision() == previous.GetRevision() && !newExpiry.Equal(oldExpiry)) {
		return errors.New("conflicting dataset command replay")
	}
	r.command = proto.CloneOf(command)
	return nil
}

type datasetRows struct {
	Columns []string
	Rows    []DatasetRow
}

func (d datasetRows) validate(input *runnerpb.DatasetInput) error {
	start, end := input.GetStartRow(), input.GetEndRow()
	if int64(len(d.Rows)) != end-start || len(d.Columns) == 0 {
		return errors.New("invalid prepared dataset shape")
	}
	seen := make([]bool, len(d.Rows))
	for i, row := range d.Rows {
		if row.Index < start || row.Index >= end || seen[row.Index-start] ||
			len(row.Values) != len(d.Columns) ||
			(input.GetReadPolicy().GetOrder() == "sequential" && row.Index != start+int64(i)) {
			return errors.New("invalid prepared dataset row")
		}
		seen[row.Index-start] = true
	}
	return nil
}

func loadDatasetRows(ctx context.Context, python string, request []byte) (datasetRows, error) {
	process := exec.CommandContext(ctx, python, "-m", "pts_platform.datasets.native_prepare")
	process.Stdin = bytes.NewReader(request)
	output, err := process.Output()
	if ctx.Err() != nil {
		return datasetRows{}, ctx.Err()
	}
	if err != nil {
		return datasetRows{}, errors.New("resolve pinned dataset for Native Runner")
	}
	var rows datasetRows
	if err := json.Unmarshal(output, &rows); err != nil {
		return datasetRows{}, errors.New("decode prepared dataset")
	}
	return rows, nil
}
