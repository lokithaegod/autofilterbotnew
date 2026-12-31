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

func TestWebhookStorage(t *testing.T) {
	if os.Getenv("REQUEST_TEST_MONGO") != "1" {
		t.Skip("requires isolated mongo")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
	defer cancel()
	conn, e := mongo.Connect(ctx, options.Client().ApplyURI("mongodb://127.0.0.1:27189"))
	if e != nil {
		t.Fatal(e)
	}
	defer conn.Disconnect(ctx)
	c := &Client{db: conn.Database("hook_" + primitive.NewObjectID().Hex())}
	defer c.db.Drop(ctx)
	if e = c.InitWebhook(ctx); e != nil {
		t.Fatal(e)
	}
	results := make(chan bool, 10)
	for range 10 {
		go func() {
			fresh, err := c.ClaimWebhook(ctx, 10, 99)
			if err != nil {
				t.Error(err)
			}
			results <- fresh
		}()
	}
	n := 0
	for range 10 {
		if <-results {
			n++
		}
	}
	if n != 1 {
		t.Fatal(n)
	}
	now := time.Now().Truncate(time.Millisecond)
	if prev, e := c.WebhookHeartbeat(ctx, 10, now); e != nil || !prev.IsZero() {
		t.Fatal(prev, e)
	}
	if prev, e := c.WebhookHeartbeat(ctx, 10, now.Add(time.Minute)); e != nil || !prev.Equal(now) {
		t.Fatal(prev, e)
	}
}
