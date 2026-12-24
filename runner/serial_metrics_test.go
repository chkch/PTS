package nativeexecutor

import (
	"context"
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"testing"
	"time"

	"github.com/chkch/PTS/runner/runnerpb"
)

func TestSerialMetricSealerUsesInstalledWheelAndDurableNumericSpool(t *testing.T) {
	for _, mode := range []string{"complete", "failed-row", "partial"} {
		t.Run(mode, func(t *testing.T) {
			python, fixture := serialTestFixture(t, "https://serial.example.test", "full-plan")
			command := publishedReceiptCommand()
			command.FormalPlan = nil
			command.Lease.Key.ProjectId = "p1"
			command.DatasetInput.Ref.ProjectId = "p1"
			command.DatasetInput.Ref.DatasetId = "data"
			command.DatasetInput.Ref.Version = 1
			command.DatasetInput.EndRow = 2
			command.SerialPlan = &runnerpb.SerialFormalPlan{PlanSha256: fixture.Digest, PlanJson: fixture.Snapshot}
			preparer, _ := NewPlanPreparer(python)
			spool := filepath.Join(t.TempDir(), "spool.sqlite")
			t.Setenv("PTS_RUNNER_METRICS_DB", spool)
			var samples []httpSample
			for i := int64(0); i < 4; i++ {
				samples = append(samples, httpSample{Index: i, At: time.Now().UTC().Add(-20 * time.Millisecond), Status: "success", Sent: true, DurationUS: 1000, BytesReceived: 3})
			}
			result := serialExecutionResult{Transactions: 2, Steps: 4}
			complete := mode != "partial"
			if mode == "failed-row" {
				samples[0].Status = "failed"
				samples = append(samples[:1], samples[2:]...)
				result.FailedTransactions = 1
				result.Steps = 3
			}
			if mode == "partial" {
				samples = samples[:1]
				result = serialExecutionResult{}
			}
			if err := sealSerialMetrics(command, preparer, samples, result, complete); err != nil {
				t.Fatal(err)
			}
			ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
			defer cancel()
			script := `import sqlite3,sys,json
with sqlite3.connect(sys.argv[1]) as db:
 rows=db.execute('SELECT payload FROM pending_batches').fetchall()
 assert len(rows)==1
 raw=rows[0][0]
 assert all(x not in raw for x in (b'snapshot',b'example.test',b'token',b'Authorization'))
 data=json.loads(raw)
 print(json.dumps({'workload':data['workload_id'],'incomplete':data['incomplete'],'schema':data['points'][0]['histogram_schema']}))`
			output, err := exec.CommandContext(ctx, python, "-I", "-c", script, spool).Output()
			if err != nil {
				t.Fatal("read durable spool", err)
			}
			var got struct {
				Workload   string
				Incomplete bool
				Schema     int
			}
			if json.Unmarshal(output, &got) != nil || got.Workload != "http-serial" || got.Incomplete == complete || got.Schema != 2 {
				t.Fatalf("wrong durable numeric spool: %s", output)
			}
			if _, err := os.Stat(spool); err != nil {
				t.Fatal(err)
			}
		})
	}
}
