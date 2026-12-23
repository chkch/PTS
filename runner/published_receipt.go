package nativeexecutor

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"os/exec"
	"path/filepath"
	"time"

	"github.com/chkch/PTS/runner/runnerpb"
	"google.golang.org/protobuf/encoding/protojson"
)

// PublishedReceiptTestConfig selects a single test Runner identity and a trusted
// Python executable with the local pts-platform models installed.
type PublishedReceiptTestConfig struct {
	NodeID       string
	AgentVersion string
	Python       string
}

// FollowPublishedReceiptTest acknowledges validated published commands on a
// dedicated test control stream. It has no formal execution handler.
func (g *RunnerGateway) FollowPublishedReceiptTest(
	ctx context.Context, local *Executor, registration *runnerpb.RegisterRequest,
	config PublishedReceiptTestConfig,
) error {
	if !config.matchesRegistration(registration) {
		return ErrInvalid
	}
	return g.followCommands(ctx, local, registration, nil, nil, &config, false, false)
}

func (config PublishedReceiptTestConfig) matchesRegistration(registration *runnerpb.RegisterRequest) bool {
	return config.NodeID != "" && config.NodeID == registration.GetNodeId() &&
		config.AgentVersion != "" && config.AgentVersion == registration.GetAgentVersion() &&
		filepath.IsAbs(config.Python)
}

func (config PublishedReceiptTestConfig) validate(ctx context.Context, command *runnerpb.RunnerCommand) error {
	plan := command.GetFormalPlan()
	published, err := snapshotPublication(plan.GetSnapshotJson())
	if err != nil || !published || command.GetLease().GetStopRequested() ||
		!datasetDigest.MatchString(plan.GetPlanSha256()) {
		return ErrInvalid
	}
	request, err := protojson.Marshal(command)
	if err != nil {
		return ErrInvalid
	}
	bounded, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()
	process := exec.CommandContext(bounded, config.Python, "-I", "-m",
		"pts_platform.datasets.native_plan", "--validate-published-receipt")
	process.Stdin = bytes.NewReader(request)
	if err := process.Run(); err != nil {
		if bounded.Err() != nil {
			return bounded.Err()
		}
		return ErrInvalid
	}
	return bounded.Err()
}

// Detect the marker even when its value is null. Duplicate keys in either
// enclosing object would make the decision depend on the JSON parser.
func snapshotPublication(snapshot []byte) (bool, error) {
	root, err := snapshotObject(snapshot)
	if err != nil || root["payload"] == nil {
		return false, err
	}
	payload, err := snapshotObject(root["payload"])
	return payload["publication"] != nil, err
}

func snapshotObject(value []byte) (map[string]json.RawMessage, error) {
	decoder := json.NewDecoder(bytes.NewReader(value))
	if token, err := decoder.Token(); err != nil || token != json.Delim('{') {
		return nil, ErrInvalid
	}
	fields := make(map[string]json.RawMessage)
	for decoder.More() {
		token, err := decoder.Token()
		key, isKey := token.(string)
		if err != nil || !isKey || fields[key] != nil {
			return nil, ErrInvalid
		}
		var raw json.RawMessage
		if err := decoder.Decode(&raw); err != nil {
			return nil, ErrInvalid
		}
		fields[key] = raw
	}
	if token, err := decoder.Token(); err != nil || token != json.Delim('}') {
		return nil, ErrInvalid
	}
	if _, err := decoder.Token(); err != io.EOF {
		return nil, ErrInvalid
	}
	return fields, nil
}
