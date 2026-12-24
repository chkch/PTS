package nativeexecutor

import (
	"context"
	"github.com/chkch/PTS/runner/runnerpb"
	"time"
)

// AuthorizeSerialStep rechecks the exact persisted step through the node's mTLS
// connection. Repeat for each target connection; endpoint checks remain required.
func (g *RunnerGateway) AuthorizeSerialStep(ctx context.Context, commandID, fence int64,
	planDigest string, stepNumber int32, stepDigest string,
) error {
	if commandID <= 0 || fence <= 0 || stepNumber < 1 || stepNumber > 100 ||
		!datasetDigest.MatchString(planDigest) || !datasetDigest.MatchString(stepDigest) {
		return ErrInvalid
	}
	bounded, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()
	_, err := g.client.AuthorizeSerialConnection(bounded, &runnerpb.AuthorizeSerialConnectionRequest{
		CommandId: commandID, FencingToken: fence,
		Step: &runnerpb.SerialStepIdentity{PlanSha256: planDigest, StepNumber: stepNumber, StepSha256: stepDigest},
	})
	return err
}

func validSerialExecutionIdentity(step *runnerpb.SerialStepIdentity) bool {
	return step != nil && step.RowIndex != nil && step.Revision != nil &&
		step.GetRowIndex() >= 0 && step.GetRevision() >= 0 &&
		step.GetStepNumber() >= 1 && step.GetStepNumber() <= 100 &&
		datasetDigest.MatchString(step.GetPlanSha256()) && datasetDigest.MatchString(step.GetStepSha256())
}

// AuthorizeSerialExecutionStep grants one connection for the full plan's exact
// allocated transaction position. Call after endpoint checks, immediately before dialing.
func (g *RunnerGateway) AuthorizeSerialExecutionStep(ctx context.Context, commandID, fence int64,
	step *runnerpb.SerialStepIdentity,
) error {
	if commandID <= 0 || fence <= 0 || !validSerialExecutionIdentity(step) {
		return ErrInvalid
	}
	bounded, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()
	_, err := g.client.AuthorizeSerialConnection(bounded, &runnerpb.AuthorizeSerialConnectionRequest{
		CommandId: commandID, FencingToken: fence, Step: step,
	})
	return err
}

// ConfirmSerialExecutionStep may be retried with exactly the same identity and
// outcome. It never retries target traffic, and validates the returned transition.
func (g *RunnerGateway) ConfirmSerialExecutionStep(ctx context.Context, commandID, fence int64,
	step *runnerpb.SerialStepIdentity, succeeded bool,
) (*runnerpb.SerialProgress, error) {
	if commandID <= 0 || fence <= 0 || !validSerialExecutionIdentity(step) {
		return nil, ErrInvalid
	}
	bounded, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()
	progress, err := g.client.ConfirmSerialStep(bounded, &runnerpb.ConfirmSerialStepRequest{
		CommandId: commandID, FencingToken: fence, Step: step, Succeeded: &succeeded,
	})
	if err != nil {
		return nil, err
	}
	if progress == nil || progress.GetRowIndex() < 0 || progress.GetStepNumber() < 1 || progress.GetStepNumber() > 100 ||
		progress.GetRevision() != step.GetRevision()+1 || progress.GetFailedTransactions() < 0 || progress.GetFailedTransactions() > maxPlanRows {
		return nil, ErrInvalid
	}
	nextRow := progress.GetRowIndex() == step.GetRowIndex()+1 && progress.GetStepNumber() == 1
	nextStep := progress.GetRowIndex() == step.GetRowIndex() && progress.GetStepNumber() == step.GetStepNumber()+1
	if (!nextRow && !nextStep) || (!succeeded && (!nextRow || progress.GetFailedTransactions() == 0)) || (progress.GetComplete() && !nextRow) {
		return nil, ErrInvalid
	}
	return progress, nil
}
