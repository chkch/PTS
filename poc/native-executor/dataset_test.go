package nativeexecutor

import (
	"context"
	"encoding/json"
	"errors"
	"strings"
	"testing"
	"time"

	"github.com/chkch/PTS/poc/native-executor/runnerpb"
	"google.golang.org/protobuf/proto"
	"google.golang.org/protobuf/types/known/timestamppb"
)

func TestDatasetPreparationReplayKeepsCursor(t *testing.T) {
	digest := strings.Repeat("a", 64)
	command := &runnerpb.RunnerCommand{
		CommandId:  1,
		NoticeType: runnerpb.LeaseNoticeType_LEASE_NOTICE_TYPE_RESERVED,
		Lease: &runnerpb.OpenLease{
			Key:          &runnerpb.LeaseKey{ProjectId: "p", RunId: "r", ShardId: "s", Attempt: 1},
			FencingToken: 7, ExpiresAt: timestamppb.New(time.Now().Add(time.Minute)),
		},
		DatasetInput: &runnerpb.DatasetInput{
			Ref: &runnerpb.DatasetReference{ProjectId: "p", DatasetId: "d", Version: 1,
				ContentSha256: digest, SchemaSha256: digest},
			StartRow: 2, EndRow: 4,
			ReadPolicy: &runnerpb.DatasetReadPolicy{Mode: "unique", Exhaustion: "stop_chain", Order: "random"},
		},
	}
	loads := 0
	preparer := &DatasetPreparer{load: func(context.Context, *runnerpb.RunnerCommand) (datasetRows, error) {
		loads++
		return datasetRows{Columns: []string{"value"}, Rows: []DatasetRow{
			{Index: 3, Values: []json.RawMessage{json.RawMessage("9007199254740993")}},
			{Index: 2, Values: []json.RawMessage{json.RawMessage("null")}},
		}}, nil
	}}
	ctx := context.Background()
	reader, err := preparer.Prepare(ctx, command)
	if err != nil {
		t.Fatal(err)
	}
	first, err := reader.NextRow()
	if err != nil || first.Index != 3 || string(first.Values[0]) != "9007199254740993" {
		t.Fatalf("unexpected first row or error: index=%d err=%v", first.Index, err)
	}
	renewed := proto.CloneOf(command)
	renewed.Lease.Revision++
	renewed.Lease.ExpiresAt = timestamppb.New(command.Lease.ExpiresAt.AsTime().Add(time.Minute))
	replayed, err := preparer.Prepare(ctx, renewed)
	if err != nil || replayed != reader || loads != 1 {
		t.Fatalf("replay changed preparation: loads=%d err=%v", loads, err)
	}
	second, err := reader.NextRow()
	if err != nil || second.Index != 2 {
		t.Fatalf("replay reset the cursor: index=%d err=%v", second.Index, err)
	}
	var exhausted *DatasetExhausted
	if _, err := reader.NextRow(); !errors.As(err, &exhausted) || exhausted.Action != "stop_chain" {
		t.Fatalf("wrong exhaustion result: %v", err)
	}
	if _, err := preparer.Prepare(ctx, command); err == nil {
		t.Fatal("stale replay accepted")
	}
	conflicting := proto.CloneOf(renewed)
	conflicting.Lease.FencingToken++
	if _, err := preparer.Prepare(ctx, conflicting); err == nil {
		t.Fatal("conflicting fence accepted")
	}
	failed := proto.CloneOf(command)
	failed.CommandId++
	failed.DatasetInput.StartRow = 3
	failed.DatasetInput.EndRow = 5
	if _, err := preparer.Prepare(ctx, failed); err == nil {
		t.Fatal("out-of-range row accepted")
	}
	failed.DatasetInput.StartRow = 2
	failed.DatasetInput.EndRow = 4
	if _, err := preparer.Prepare(ctx, failed); err != nil || loads != 3 {
		t.Fatalf("preparation failure prevented retry: loads=%d err=%v", loads, err)
	}
	reader.command.Lease.ExpiresAt = timestamppb.New(time.Now().Add(-time.Second))
	if _, err := reader.NextRow(); !errors.Is(err, context.DeadlineExceeded) {
		t.Fatalf("reader accepted an expired lease: %v", err)
	}
	expired := proto.CloneOf(command)
	expired.Lease.ExpiresAt = timestamppb.New(time.Now().Add(-time.Second))
	if _, err := preparer.Prepare(ctx, expired); !errors.Is(err, context.DeadlineExceeded) || loads != 3 {
		t.Fatalf("expired command reached storage: loads=%d err=%v", loads, err)
	}
}
