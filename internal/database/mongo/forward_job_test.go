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

func TestForwardJobRecovery(t *testing.T) {
	if os.Getenv("REQUEST_TEST_MONGO") != "1" {
		t.Skip("requires isolated mongod")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	client, e := mongo.Connect(ctx, options.Client().ApplyURI("mongodb://127.0.0.1:27189"))
	if e != nil {
		t.Fatal(e)
	}
	defer client.Disconnect(ctx)
	c := &Client{db: client.Database("test_forward_" + primitive.NewObjectID().Hex())}
	defer c.db.Drop(ctx)
	key := "account/42"
	job := ForwardJob{Owner: 101, Source: "@a", EndSource: "@a", Target: "@b", First: 1, Last: 158096, DelaySeconds: 20, Lease: "old"}
	must := func(e error) {
		t.Helper()
		if e != nil {
			t.Fatal(e)
		}
	}
	must(c.StartForwardJob(ctx, key, job))
	if c.StartForwardJob(ctx, key, job) == nil {
		t.Fatal("duplicate launch")
	}
	if j, active, e := c.RecoverForwardJob(ctx, key, "new"); e != nil || !active || j.Lease != "" {
		t.Fatal("overlap", j, e)
	}
	must(c.ForwardJobAction(ctx, key, "old", "pin", "-1000000000001", "-1000000000002"))
	must(c.ForwardJobAction(ctx, key, "old", "pause"))
	must(c.ForwardJobAction(ctx, key, "old", "renew"))
	if c.ForwardJobAction(ctx, key, "old", "send") == nil {
		t.Fatal("paused send")
	}
	must(c.ForwardJobAction(ctx, key, "old", "release"))
	j, active, e := c.RecoverForwardJob(ctx, key, "new")
	if e != nil || !active || j.Lease != "new" || !j.Paused || j.Source != "-1000000000001" || j.Target != "-1000000000002" || j.Last != job.Last || j.DelaySeconds != 20 {
		t.Fatal("restore", j, e)
	}
	must(c.ForwardJobAction(ctx, key, "new", "resume"))
	must(c.ForwardJobAction(ctx, key, "new", "send"))
	// Simulate death without shutdown. Competing replacements must elect one sender.
	_, e = c.db.Collection(forwardJobs).UpdateOne(ctx, bson.M{"_id": key}, bson.M{"$set": bson.M{"until": time.Now().Add(-time.Second)}})
	must(e)
	winners := make(chan string, 8)
	for range 8 {
		go func() { r, _, _ := c.RecoverForwardJob(ctx, key, primitive.NewObjectID().Hex()); winners <- r.Lease }()
	}
	winner := ""
	for range 8 {
		if w := <-winners; w != "" {
			if winner != "" {
				t.Fatal("two winners")
			}
			winner = w
		}
	}
	if winner == "" {
		t.Fatal("no takeover")
	}
	for _, a := range []string{"send", "renew", "stop", "finish"} {
		if c.ForwardJobAction(ctx, key, "new", a) == nil {
			t.Fatal("stale lease", a)
		}
	}
	must(c.ForwardJobAction(ctx, key, winner, "stop"))
	must(c.ForwardJobAction(ctx, key, winner, "release"))
	if _, active, e := c.RecoverForwardJob(ctx, key, "again"); active || e != nil {
		t.Fatal("manual stop resumed", e)
	}
	must(c.StartForwardJob(ctx, key, job))
	must(c.ForwardJobAction(ctx, key, "old", "finish"))
	if _, active, e := c.RecoverForwardJob(ctx, key, "again"); active || e != nil {
		t.Fatal("completed job resumed", e)
	}
}
