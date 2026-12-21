package mongo

import (
	"context"
	"go.mongodb.org/mongo-driver/bson/primitive"
	"go.mongodb.org/mongo-driver/mongo"
	"go.mongodb.org/mongo-driver/mongo/options"
	"os"
	"testing"
	"time"
)

func TestRequestStore(t *testing.T) {
	if os.Getenv("REQUEST_TEST_MONGO") != "1" {
		t.Skip("requires isolated local mongod on 27189")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	client, err := mongo.Connect(ctx, options.Client().ApplyURI("mongodb://127.0.0.1:27189").SetServerSelectionTimeout(3*time.Second))
	if err != nil {
		t.Fatal(err)
	}
	defer client.Disconnect(ctx)
	db := &Client{db: client.Database("test_requests_" + primitive.NewObjectID().Hex())}
	defer db.db.Drop(ctx)
	if err = db.EnsureRequestIndexes(ctx); err != nil {
		t.Fatal(err)
	}
	day := time.Now().UTC().Truncate(24 * time.Hour)
	now := day.Add(3 * time.Hour)
	q := RequestTitle{Title: "synthetic sample", Year: "2026", Audio: "tam"}
	add := func(item RequestTitle, user int64, when time.Time) {
		if e := db.RecordMiss(ctx, item, user, when.Truncate(24*time.Hour), when); e != nil {
			t.Fatal(e)
		}
	}
	add(q, 1, now.Add(-24*time.Hour))
	for i := 1; i <= 50; i++ {
		add(q, int64(i), now)
	}
	add(q, 1, now.Add(10*time.Second))
	add(q, 1, now.Add(2*time.Minute))
	other := q
	other.Year = "1999"
	add(other, 1, now)
	report, e := db.RequestStats(ctx, day.Add(-24*time.Hour), day.Add(24*time.Hour), "")
	if e != nil || report.Users != 50 || report.Searches != 53 || report.Pending != 2 {
		t.Fatalf("report %+v err %v", report, e)
	}
	candidates, e := db.DemandCandidates(ctx)
	if e != nil || len(candidates) != 1 {
		t.Fatalf("candidates %v %v", candidates, e)
	}
	id := candidates[0].ID
	for i := 0; i < 2; i++ {
		ok, err := db.ClaimDemand(ctx, id, 50)
		if err != nil || ok != (i == 0) {
			t.Fatalf("claim %v %v", ok, err)
		}
	}
	if err = db.DemandChecked(ctx, candidates[0]); err != nil {
		t.Fatal(err)
	}
	if _, e = db.NextRequest(ctx, now.Add(time.Hour), day); e != nil {
		t.Fatal(e)
	}
	if ok, e := db.SetRequestStatus(ctx, id, Pending, Ignored, now); !ok || e != nil {
		t.Fatal(e)
	}
	add(q, 55, now)
	row, e := db.RequestStats(ctx, day, day.Add(24*time.Hour), id)
	if e != nil || row.Users != 50 || row.Searches != 51 || row.Ignored != 1 {
		t.Fatalf("ignored %+v err %v", row, e)
	}
	if ok, e := db.SetRequestStatus(ctx, id, Ignored, Pending, now); !ok || e != nil {
		t.Fatal(e)
	}
	if ok, e := db.SetRequestStatus(ctx, id, Pending, Fulfilled, now); !ok || e != nil {
		t.Fatal(e)
	}
	report, e = db.RequestStats(ctx, day, day.Add(24*time.Hour), "")
	if e != nil || report.Completed != 1 || report.Fulfilled != 1 || report.Pending != 1 {
		t.Fatalf("fulfilled %+v err %v", report, e)
	}
}
