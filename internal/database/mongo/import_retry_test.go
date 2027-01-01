package mongo

import (
	"context"
	"go.mongodb.org/mongo-driver/bson"
	"go.mongodb.org/mongo-driver/bson/primitive"
	"go.mongodb.org/mongo-driver/mongo"
	"go.mongodb.org/mongo-driver/mongo/options"
	"os"
	"testing"
	"time"
)

func TestImportRetry(t *testing.T) {
	if os.Getenv("REQUEST_TEST_MONGO") != "1" {
		t.Skip("requires isolated MongoDB")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	cl, e := mongo.Connect(ctx, options.Client().ApplyURI("mongodb://127.0.0.1:27189"))
	if e != nil {
		t.Fatal(e)
	}
	defer cl.Disconnect(ctx)
	c := &Client{db: cl.Database("test_queue_" + primitive.NewObjectID().Hex())}
	defer c.db.Drop(ctx)
	now := time.Now().Truncate(time.Second)
	q := RequestTitle{Title: "sample movie", Year: "2026"}
	if e = c.QueueImport(ctx, q, now); e != nil {
		t.Fatal(e)
	}
	claim := func(mins int, want bool) RequestTitle {
		t.Helper()
		at := now.Add(time.Duration(mins) * time.Minute)
		got, e := c.ClaimImport(ctx, at.Add(-24*time.Hour), at, 5*time.Minute)
		if want && (e != nil || got.ID != importID(q)) || !want && e != mongo.ErrNoDocuments {
			t.Fatal(mins, got, e)
		}
		return got
	}
	row := claim(0, true)
	claim(0, false)
	if e = c.ImportFinished(ctx, row.ID, "waiting", now); e != nil {
		t.Fatal(e)
	}
	rows, e := c.PendingImports(ctx, now, 0)
	if e != nil || len(rows) != 1 || rows[0].Title != q.Title || rows[0].Stage != "waiting" {
		t.Fatal(rows, e)
	}
	claim(1, true)
	if e = c.ImportFinished(ctx, row.ID, "failed", now.Add(time.Minute)); e != nil {
		t.Fatal(e)
	}
	claim(15, false)
	claim(16, true)
	if e = c.ImportFinished(ctx, row.ID, "existing", now.Add(16*time.Minute)); e != nil {
		t.Fatal(e)
	}
	claim(20, false)
	if rows, e = c.PendingImports(ctx, now.Add(20*time.Minute), 0); e != nil || len(rows) > 0 {
		t.Fatal(rows, e)
	}
	_, e = c.db.Collection(importQueue).UpdateOne(ctx, bson.M{"_id": row.ID}, bson.M{"$unset": bson.M{"stage": ""}, "$set": bson.M{"failed": true}})
	if e != nil {
		t.Fatal(e)
	}
	claim(32, true)
	claim(1441, false)
	if e = c.StartForwardJob(ctx, "test", ForwardJob{Owner: 12, Lease: "1"}); e != nil {
		t.Fatal(e)
	}
	if ok, e := c.ImportAccountReserved(ctx, "test"); !ok || e != nil {
		t.Fatal(ok, e)
	}
	if ok, e := c.ImportAccountReserved(ctx, "other"); ok || e != nil {
		t.Fatal(ok, e)
	}
	if ok, e := c.ReserveImport(ctx, 100); !ok || e != nil {
		t.Fatal(ok, e)
	}
	release := func() {
		t.Helper()
		if err := c.ReleaseRefusedImport(ctx, 100); err != nil {
			t.Fatal(err)
		}
	}
	release()
	if ok, e := c.ReserveImport(ctx, 100); !ok || e != nil {
		t.Fatal("retry blocked", e)
	}
	if e = c.ConfirmImport(ctx, 100); e != nil {
		t.Fatal(e)
	}
	release()
	if ok, e := c.ReserveImport(ctx, 100); ok || e != nil {
		t.Fatal("duplicate", e)
	}
}
