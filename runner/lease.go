package nativeexecutor

import (
	"context"
	"errors"
	"math"
	"strconv"
)

var ErrLeaseUnconfirmed = errors.New("LEASE_STOP_UNCONFIRMED")

type LeaseStopConfirmation struct {
	FencingToken      uint64 `json:"fencing_token"`
	DatasetExhaustion string `json:"dataset_exhaustion,omitempty"`
}

func leaseRunID(token uint64) string {
	return "lease-" + strconv.FormatUint(token, 10)
}

// PrepareLease binds a local run to the database-issued fence and deadline.
func (e *Executor) PrepareLease(spec Spec) (string, error) {
	return e.prepareLease(spec, nil)
}

func (e *Executor) prepareLease(spec Spec, dataset *DatasetReader) (string, error) {
	if spec.RunID != "" || spec.FencingToken == 0 || spec.FencingToken > math.MaxInt64 {
		return "", ErrInvalid
	}
	spec.RunID = leaseRunID(spec.FencingToken)
	// The PostgreSQL ledger issues the initial lease at revision zero.
	if err := e.prepare(spec, dataset); err != nil {
		return "", err
	}
	return spec.RunID, nil
}

// StopLease waits for local termination before confirming the lease.
func (e *Executor) StopLease(ctx context.Context, token uint64) (LeaseStopConfirmation, error) {
	if err := e.Stop(ctx, leaseRunID(token), token); err != nil {
		return LeaseStopConfirmation{}, err
	}
	return LeaseStopConfirmation{FencingToken: token}, nil
}

// ConfirmLeaseStopped checks for termination without changing the task's state.
func (e *Executor) ConfirmLeaseStopped(
	ctx context.Context, token uint64,
) (LeaseStopConfirmation, error) {
	id := leaseRunID(token)
	status, err := e.Status(id)
	if err != nil {
		return LeaseStopConfirmation{}, err
	}
	if status.FencingToken != token {
		return LeaseStopConfirmation{}, ErrStale
	}
	switch status.State {
	case Completed, Failed, Stopped, Expired:
		// The state may become terminal before the process group is cleaned up.
		final, err := e.Wait(ctx, id)
		if err != nil {
			return LeaseStopConfirmation{}, err
		}
		return LeaseStopConfirmation{FencingToken: token, DatasetExhaustion: final.DatasetExhaustion}, nil
	default:
		return LeaseStopConfirmation{}, ErrLeaseUnconfirmed
	}
}
