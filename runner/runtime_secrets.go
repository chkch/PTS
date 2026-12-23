package nativeexecutor

import (
	"bytes"
	"context"
	"encoding/json"
	"net/http"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/chkch/PTS/runner/runnerpb"
	"golang.org/x/net/http/httpguts"
)

type runtimeSecretReference struct {
	SecretID string `json:"secret_id"`
	Version  int64  `json:"version"`
}

type runtimeSecretValue struct {
	Ref   runtimeSecretReference `json:"ref"`
	Value string                 `json:"value"`
}

type runtimeSecretHeader struct {
	Name   string                 `json:"name"`
	Ref    runtimeSecretReference `json:"ref"`
	Prefix string                 `json:"prefix"`
}

const deferredSecret = "pts-deferred-runtime-secret"

func planReferencesSecrets(command *runnerpb.RunnerCommand) (bool, error) {
	root, err := snapshotObject(command.GetFormalPlan().GetSnapshotJson())
	if err != nil {
		return false, err
	}
	payload, err := snapshotObject(root["payload"])
	if err != nil {
		return false, err
	}
	config, err := snapshotObject(payload["config"])
	if err != nil {
		return false, err
	}
	var auth struct{ Kind string }
	if raw := config["auth"]; len(raw) > 0 && string(raw) != "null" {
		if json.Unmarshal(raw, &auth) != nil {
			return false, ErrInvalid
		}
	}
	var headers []struct {
		Name  string
		Value json.RawMessage
	}
	if json.Unmarshal(config["headers"], &headers) != nil {
		return false, ErrInvalid
	}
	if auth.Kind == "bearer" {
		return true, nil
	}
	for _, header := range headers {
		if strings.EqualFold(header.Name, "authorization") && auth.Kind != "" {
			continue
		}
		value := bytes.TrimSpace(header.Value)
		if len(value) > 0 && value[0] == '{' {
			return true, nil
		}
	}
	return false, nil
}

func validateSecretHeaders(headers []runtimeSecretHeader, request *http.Request) error {
	if len(headers) > 128 {
		return errPreparePlan
	}
	names := map[string]bool{}
	refs := map[runtimeSecretReference]bool{}
	for _, header := range headers {
		name := strings.ToLower(header.Name)
		if name != header.Name || !httpguts.ValidHeaderFieldName(name) || names[name] ||
			header.Ref.SecretID == "" || !utf8.ValidString(header.Ref.SecretID) || utf8.RuneCountInString(header.Ref.SecretID) > 128 || header.Ref.Version <= 0 ||
			(header.Prefix != "" && (header.Prefix != "Bearer " || name != "authorization")) ||
			request.Header.Get(name) != header.Prefix+deferredSecret {
			return errPreparePlan
		}
		names[name] = true
		refs[header.Ref] = true
	}
	if len(refs) > 64 {
		return errPreparePlan
	}
	return nil
}

func resolvedValues(refs []runtimeSecretReference, values []runtimeSecretValue) (map[runtimeSecretReference]string, error) {
	if len(refs) == 0 || len(refs) > 64 || len(values) != len(refs) {
		return nil, ErrInvalid
	}
	expected := map[runtimeSecretReference]bool{}
	for _, ref := range refs {
		if expected[ref] {
			return nil, ErrInvalid
		}
		expected[ref] = true
	}
	result := make(map[runtimeSecretReference]string, len(refs))
	for _, value := range values {
		if !expected[value.Ref] || value.Value == "" || len(value.Value) > 8192 || !httpguts.ValidHeaderFieldValue(value.Value) {
			return nil, ErrInvalid
		}
		if _, exists := result[value.Ref]; exists {
			return nil, ErrInvalid
		}
		result[value.Ref] = value.Value
	}
	return result, nil
}

func (g *RunnerGateway) resolveRuntimeSecrets(ctx context.Context, command *runnerpb.RunnerCommand, refs []runtimeSecretReference) ([]runtimeSecretValue, error) {
	bounded, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()
	request := &runnerpb.ResolveRuntimeSecretsRequest{CommandId: command.GetCommandId(),
		FencingToken: command.GetLease().GetFencingToken(), PlanSha256: command.GetFormalPlan().GetPlanSha256()}
	for _, ref := range refs {
		request.References = append(request.References, &runnerpb.RuntimeSecretReference{SecretId: ref.SecretID, Version: ref.Version})
	}
	response, err := g.client.ResolveRuntimeSecrets(bounded, request)
	if err != nil {
		return nil, err
	}
	values := make([]runtimeSecretValue, 0, len(response.GetSecrets()))
	for _, value := range response.GetSecrets() {
		values = append(values, runtimeSecretValue{runtimeSecretReference{value.GetRef().GetSecretId(), value.GetRef().GetVersion()}, value.GetValue()})
	}
	if _, err := resolvedValues(refs, values); err != nil {
		return nil, err
	}
	return values, nil
}
