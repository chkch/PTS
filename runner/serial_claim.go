package nativeexecutor

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"strconv"

	"github.com/chkch/PTS/runner/runnerpb"
)

// claimSerialCommand consumes a fence before any worker starts. An existing
// marker, including an interrupted or damaged marker, never permits a restart.
func claimSerialCommand(ctx context.Context, root string, command *runnerpb.RunnerCommand) error {
	if !filepath.IsAbs(root) || command.GetSerialPlan() == nil || command.GetFormalPlan() != nil || !datasetDigest.MatchString(command.GetSerialPlan().GetPlanSha256()) {
		return ErrInvalid
	}
	return handleDatasetCommand(ctx, command, func(bounded context.Context, command *runnerpb.RunnerCommand) error {
		if command.GetDatasetInput().GetEndRow()-command.GetDatasetInput().GetStartRow() > maxPlanRows {
			return ErrInvalid
		}
		marker := filepath.Join(root, ".serial-"+strconv.FormatInt(command.GetLease().GetFencingToken(), 10))
		if err := os.Mkdir(marker, 0700); err != nil {
			if os.IsExist(err) {
				return ErrConflict
			}
			return err
		}
		// Keep even partial markers: uncertainty must not cause target traffic again.
		payload, err := json.Marshal(struct {
			Version      int                `json:"version"`
			CommandID    int64              `json:"command_id"`
			FencingToken int64              `json:"fencing_token"`
			PlanSHA256   string             `json:"plan_sha256"`
			Key          *runnerpb.LeaseKey `json:"key"`
		}{1, command.GetCommandId(), command.GetLease().GetFencingToken(), command.GetSerialPlan().GetPlanSha256(), command.GetLease().GetKey()})
		if err != nil {
			return err
		}
		file, err := os.OpenFile(filepath.Join(marker, "identity.json"), os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
		if err != nil {
			return err
		}
		_, writeErr := file.Write(payload)
		syncErr := file.Sync()
		closeErr := file.Close()
		if writeErr != nil {
			return writeErr
		}
		if syncErr != nil {
			return syncErr
		}
		if closeErr != nil {
			return closeErr
		}
		for _, directory := range []string{marker, root} {
			file, err := os.Open(directory)
			if err != nil {
				return err
			}
			syncErr, closeErr := file.Sync(), file.Close()
			if syncErr != nil {
				return syncErr
			}
			if closeErr != nil {
				return closeErr
			}
		}
		return bounded.Err()
	})
}
