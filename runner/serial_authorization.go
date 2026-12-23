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
