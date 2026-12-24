package nativeexecutor

import (
	"context"
	"strings"
	"testing"

	"github.com/chkch/PTS/runner/runnerpb"
	"google.golang.org/protobuf/proto"
)

type serialSecretRPCServer struct {
	runnerpb.UnimplementedRunnerGatewayServer
	test *testing.T
	mode string
}

func (s *serialSecretRPCServer) ResolveRuntimeSecrets(ctx context.Context, r *runnerpb.ResolveRuntimeSecretsRequest) (*runnerpb.ResolveRuntimeSecretsResponse, error) {
	if s.mode == "forbidden" {
		s.test.Error("invalid secret request reached transport")
	}
	(&serialExecutionRPCServer{test: s.test}).check(ctx, r.CommandId, r.FencingToken, r.Step)
	if r.PlanSha256 != r.GetStep().GetPlanSha256() || len(r.References) != 2 {
		s.test.Error("secret identity or reference set changed")
	}
	result := &runnerpb.ResolveRuntimeSecretsResponse{}
	for _, ref := range r.References {
		result.Secrets = append(result.Secrets, &runnerpb.ResolvedRuntimeSecret{Ref: ref, Value: "private.value." + ref.SecretId})
	}
	switch s.mode {
	case "missing":
		result.Secrets = result.Secrets[:1]
	case "injection":
		result.Secrets[0].Value = "private\r\nvalue"
	case "duplicate":
		result.Secrets[1] = result.Secrets[0]
	case "foreign":
		result.Secrets[0].Ref.Version++
	}
	return result, nil
}
func TestSerialSecretsTransportBindsPositionAndValidatesValues(t *testing.T) {
	for _, mode := range []string{"authorized", "missing", "injection", "duplicate", "foreign"} {
		t.Run(mode, func(t *testing.T) {
			gateway := testRunnerGateway(t, &serialSecretRPCServer{test: t, mode: mode})
			refs := []runtimeSecretReference{{"a", 1}, {"b", 2}}
			values, err := gateway.resolveSerialRuntimeSecrets(context.Background(), 31, 42, serialRPCIdentity(), refs)
			if mode == "authorized" {
				if err != nil || len(values) != 2 || values[0].Value != "private.value.a" {
					t.Fatal("valid batch failed", err)
				}
			} else if err != ErrInvalid || values != nil {
				t.Fatal("invalid values escaped", err)
			}
		})
	}
}
func TestSerialSecretsRejectMalformedRequestsBeforeTransport(t *testing.T) {
	for _, mode := range []string{"missing-row", "missing-revision", "negative-row", "wrong-digest", "no-refs", "duplicate", "version", "unicode-length", "wire-budget", "command", "fence"} {
		t.Run(mode, func(t *testing.T) {
			gateway := testRunnerGateway(t, &serialSecretRPCServer{test: t, mode: "forbidden"})
			step := serialRPCIdentity()
			refs := []runtimeSecretReference{{"a", 1}, {"b", 2}}
			command, fence := int64(31), int64(42)
			switch mode {
			case "missing-row":
				step.RowIndex = nil
			case "missing-revision":
				step.Revision = nil
			case "negative-row":
				step.RowIndex = proto.Int64(-1)
			case "wrong-digest":
				step.StepSha256 = "invalid"
			case "no-refs":
				refs = nil
			case "duplicate":
				refs[1] = refs[0]
			case "version":
				refs[0].Version = 0
			case "unicode-length":
				refs[0].SecretID = strings.Repeat("🧪", 129)
			case "wire-budget":
				refs = nil
				for i := 0; i < 32; i++ {
					refs = append(refs, runtimeSecretReference{strings.Repeat("🧪", 125) + string(rune('A'+i)), 1})
				}
			case "command":
				command = 0
			case "fence":
				fence = 0
			}
			if values, err := gateway.resolveSerialRuntimeSecrets(context.Background(), command, fence, step, refs); err != ErrInvalid || values != nil {
				t.Fatal("invalid request accepted", err)
			}
		})
	}
}
