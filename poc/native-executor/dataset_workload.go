package nativeexecutor

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"sync"

	"github.com/chkch/PTS/poc/native-executor/runnerpb"
)

// DatasetWorkload starts a trusted local executable with P04 rows on stdin.
// Keep one handler per executor across control-stream reconnects.
type DatasetWorkload struct {
	local      *Executor
	preparer   *DatasetPreparer
	executable string
	args       []string
	mu         sync.Mutex
}

func NewDatasetWorkload(local *Executor, preparer *DatasetPreparer, executable string, args ...string) (*DatasetWorkload, error) {
	if local == nil || local.supervisorPath == "" || preparer == nil || preparer.load == nil {
		return nil, ErrInvalid
	}
	if !validExecutable(executable, args) {
		return nil, ErrInvalid
	}
	return &DatasetWorkload{local: local, preparer: preparer, executable: executable,
		args: append([]string(nil), args...)}, nil
}

// Handle can be passed to FollowDatasetCommands. A successful start can be
// acknowledged immediately. The supervisor and writer outlive the stream.
func (w *DatasetWorkload) Handle(ctx context.Context, command *runnerpb.RunnerCommand) error {
	w.mu.Lock()
	defer w.mu.Unlock()
	reader, err := w.preparer.Prepare(ctx, command)
	if err != nil {
		return err
	}
	lease := command.GetLease()
	token := uint64(lease.GetFencingToken())
	revision := uint64(lease.GetRevision())
	deadline := lease.GetExpiresAt().AsTime()
	id := leaseRunID(token)
	r, err := w.local.lookup(id)
	if errors.Is(err, ErrNotFound) {
		if err := ctx.Err(); err != nil {
			return err
		}
		// The existing exclusive work directory also prevents this fence
		// from starting again after the Runner process restarts.
		if _, err := w.local.prepareLease(Spec{
			Executable: w.executable, Args: w.args, FencingToken: token,
			Revision: revision, LeaseDeadline: deadline,
		}, reader); err != nil {
			return err
		}
		return w.local.Start(id, token)
	}
	if err != nil {
		return err
	}
	r.mu.Lock()
	sameReader, started, status := r.dataset == reader, r.cmd != nil, r.status
	r.mu.Unlock()
	if !sameReader {
		return ErrConflict
	}
	if !started {
		return ErrStart
	}
	if status.State == Running && revision > status.Revision && deadline.After(status.LeaseDeadline) {
		return w.local.RenewLease(id, token, revision, deadline)
	}
	return nil
}

type datasetDelivery struct {
	exhaustion string
	err        error
}

func (r *DatasetReader) deliver(input io.Writer) datasetDelivery {
	encoder := json.NewEncoder(input)
	header := struct {
		Columns []string `json:"columns"`
	}{Columns: r.Columns()}
	if err := encoder.Encode(header); err != nil {
		return datasetDelivery{err: err}
	}
	for {
		row, err := r.NextRow()
		var exhausted *DatasetExhausted
		if errors.As(err, &exhausted) {
			end := struct {
				Exhaustion string `json:"exhaustion"`
			}{Exhaustion: exhausted.Action}
			return datasetDelivery{exhaustion: exhausted.Action, err: encoder.Encode(end)}
		}
		if err != nil {
			return datasetDelivery{err: err}
		}
		if err := encoder.Encode(row); err != nil {
			return datasetDelivery{err: err}
		}
	}
}
