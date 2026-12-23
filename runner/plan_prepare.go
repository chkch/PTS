package nativeexecutor

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"math"
	"net/http"
	"os/exec"
	"path/filepath"
	"strings"
	"time"

	"github.com/chkch/PTS/runner/runnerpb"
	"google.golang.org/protobuf/encoding/protojson"
)

const (
	maxPlanRows  = 20
	maxPlanBytes = 256 * 1024
)

var errPreparePlan = errors.New("prepare pinned formal plan")

// PlanPreparer uses the local pts-platform installation and PTS_RUNNER_DATASET_DSN.
type PlanPreparer struct {
	python string
}

func NewPlanPreparer(python string) (*PlanPreparer, error) {
	if !filepath.IsAbs(python) {
		return nil, ErrInvalid
	}
	return &PlanPreparer{python: python}, nil
}

// PreparedPlan holds a finite batch in memory. Exhaustion is the selected
// policy; the caller must finish the batch before reporting exhaustion.
type PreparedPlan struct {
	Rows       []PreparedPlanRow
	Exhaustion string
}

type PreparedPlanRow struct {
	Index          int64
	secretHeaders  []runtimeSecretHeader
	request        *http.Request
	connectTimeout time.Duration
	requestTimeout time.Duration
}

// Prepare renders an entire formal command without sending target requests.
// Use the formal handler's lease-bounded context and supplied TargetClient.
func (p *PlanPreparer) Prepare(ctx context.Context, command *runnerpb.RunnerCommand) (*PreparedPlan, error) {
	if p == nil || p.python == "" || command.GetFormalPlan() == nil {
		return nil, ErrInvalid
	}
	var batch *PreparedPlan
	err := handleDatasetCommand(ctx, command, func(ctx context.Context, command *runnerpb.RunnerCommand) error {
		input := command.GetDatasetInput()
		if input.GetEndRow()-input.GetStartRow() > maxPlanRows {
			return ErrInvalid
		}
		request, err := protojson.Marshal(command)
		if err != nil {
			return errPreparePlan
		}
		deferred, err := planReferencesSecrets(command)
		if err != nil {
			return errPreparePlan
		}
		args := []string{"-m", "pts_platform.datasets.native_plan"}
		if deferred {
			published, err := snapshotPublication(command.GetFormalPlan().GetSnapshotJson())
			if err != nil || !published {
				return errPreparePlan
			}
			args = append(args, "--defer-runtime-secrets")
		}
		process := exec.CommandContext(ctx, p.python, args...)
		process.Stdin = bytes.NewReader(request)
		output, err := process.Output()
		if ctx.Err() != nil {
			return ctx.Err()
		}
		if err != nil || len(output) > maxPlanBytes {
			return errPreparePlan
		}
		batch, err = decodePreparedPlan(input, output)
		if err == nil {
			for _, row := range batch.Rows {
				if deferred != (len(row.secretHeaders) > 0) {
					return errPreparePlan
				}
			}
		}
		return err
	})
	if err != nil {
		return nil, err
	}
	return batch, nil
}

func decodePreparedPlan(input *runnerpb.DatasetInput, output []byte) (*PreparedPlan, error) {
	var rendered struct {
		ConnectMS     int64                 `json:"connect_timeout_ms"`
		RequestMS     int64                 `json:"request_timeout_ms"`
		SecretHeaders []runtimeSecretHeader `json:"secret_headers"`
		Rows          []struct {
			Index   *int64
			Method  string
			URL     string
			Headers map[string]string
			Body    *string
		}
	}
	start, end := input.GetStartRow(), input.GetEndRow()
	const maxTimeoutMS = math.MaxInt64 / int64(time.Millisecond)
	if err := json.Unmarshal(output, &rendered); err != nil || int64(len(rendered.Rows)) != end-start ||
		rendered.ConnectMS <= 0 || rendered.ConnectMS > maxTimeoutMS ||
		rendered.RequestMS <= 0 || rendered.RequestMS > maxTimeoutMS {
		return nil, errPreparePlan
	}

	policy := input.GetReadPolicy()
	batch := &PreparedPlan{Rows: make([]PreparedPlanRow, 0, len(rendered.Rows)), Exhaustion: policy.GetExhaustion()}
	seen := make([]bool, len(rendered.Rows))
	for i, row := range rendered.Rows {
		if row.Index == nil || *row.Index < start || *row.Index >= end || seen[*row.Index-start] ||
			(policy.GetOrder() == "sequential" && *row.Index != start+int64(i)) ||
			(row.Method != http.MethodGet && row.Method != http.MethodPost) {
			return nil, errPreparePlan
		}
		var body io.Reader
		if row.Body != nil {
			body = strings.NewReader(*row.Body)
		}
		request, err := http.NewRequest(row.Method, row.URL, body)
		if err != nil || !request.URL.IsAbs() {
			return nil, errPreparePlan
		}
		for name, value := range row.Headers {
			request.Header.Set(name, value)
		}
		if validateSecretHeaders(rendered.SecretHeaders, request) != nil {
			return nil, errPreparePlan
		}
		seen[*row.Index-start] = true
		batch.Rows = append(batch.Rows, PreparedPlanRow{
			Index: *row.Index, request: request, secretHeaders: rendered.SecretHeaders,
			connectTimeout: time.Duration(rendered.ConnectMS) * time.Millisecond,
			requestTimeout: time.Duration(rendered.RequestMS) * time.Millisecond,
		})
	}
	return batch, nil
}

// Do sends the rendered request through the scoped target client. The caller
// must close a successful response body.
func (row PreparedPlanRow) Do(ctx context.Context, target *TargetClient) (*http.Response, error) {
	if row.request == nil || target == nil {
		return nil, ErrInvalid
	}
	bounded, cancel := context.WithTimeout(ctx, row.requestTimeout)
	request := row.request.Clone(bounded)
	if request.GetBody != nil {
		body, err := request.GetBody()
		if err != nil {
			cancel()
			return nil, errPreparePlan
		}
		request.Body = body
	}
	failSecret := func(err error) (*http.Response, error) {
		if request.Body != nil {
			_ = request.Body.Close()
		}
		cancel()
		return nil, err
	}
	if len(row.secretHeaders) > 0 {
		if target.resolveSecrets == nil {
			return failSecret(errPreparePlan)
		}
		refs := []runtimeSecretReference{}
		seen := map[runtimeSecretReference]bool{}
		for _, header := range row.secretHeaders {
			if !seen[header.Ref] {
				refs = append(refs, header.Ref)
				seen[header.Ref] = true
			}
		}
		values, err := target.resolveSecrets(bounded, refs)
		if err != nil {
			return failSecret(err)
		}
		resolved, err := resolvedValues(refs, values)
		if err != nil {
			return failSecret(err)
		}
		for _, header := range row.secretHeaders {
			request.Header.Set(header.Name, header.Prefix+resolved[header.Ref])
		}
	}
	response, err := target.do(request, row.connectTimeout)
	if err != nil {
		cancel()
		return nil, err
	}
	response.Body = &scopedResponseBody{ReadCloser: response.Body, release: cancel}
	return response, nil
}
