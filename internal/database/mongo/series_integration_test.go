package mongo

import (
	"context"
	"os"
	"testing"
	"time"

	"go.mongodb.org/mongo-driver/bson"
	"go.mongodb.org/mongo-driver/bson/primitive"
	"go.mongodb.org/mongo-driver/mongo"
	"go.mongodb.org/mongo-driver/mongo/options"
)

// Opt-in only. Uses a new random database on a local disposable test instance.
func TestLocalSeriesTools(t *testing.T) {
	if os.Getenv("CB_TEST_LOCAL_MONGO") != "1" {
		t.Skip("requires a local test mongod on port 27891")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	check := func(e error) {
		t.Helper()
		if e != nil {
			t.Fatal(e)
		}
	}
	conn, e := mongo.Connect(ctx, options.Client().ApplyURI("mongodb://127.0.0.1:27891").SetServerSelectionTimeout(5*time.Second))
	check(e)
	defer conn.Disconnect(ctx)
	c := &Client{db: conn.Database("cb_test_" + primitive.NewObjectID().Hex())}
	defer c.db.Drop(ctx)
	check(c.EnsureSeriesIndexes(ctx))
	check(c.EnsureMetricIndexes(ctx))
	for _, first := range []bool{true, false} {
		added, e := c.FollowSeries(ctx, 42, "example", []string{"S01E01"})
		check(e)
		if added != first {
			t.Fatal("not idempotent")
		}
	}
	list, e := c.UserSeries(ctx, 42)
	check(e)
	if len(list) != 1 {
		t.Fatal(list)
	}
	id := list[0].ID
	check(c.ChangeSeries(ctx, 41, id, "remove"))
	_, e = c.db.Collection(seriesFollows).UpdateOne(ctx, bson.M{"_id": id}, bson.M{"$set": bson.M{"next": time.Now().Add(-time.Minute)}})
	check(e)
	item, e := c.ClaimSeries(ctx)
	check(e)
	if item.ID != id || len(item.Seen) != 1 {
		t.Fatal(item)
	}
	second, e := c.ClaimSeries(ctx)
	check(e)
	if !second.ID.IsZero() {
		t.Fatal("lease ignored")
	}
	codes := []string{"S01E02"}
	for _, expected := range []bool{true, false} {
		ok, e := c.MarkEpisodes(ctx, item, codes)
		check(e)
		if ok != expected {
			t.Fatal("duplicate delivery")
		}
	}
	check(c.RetryEpisodes(ctx, item, codes, time.Minute))
	check(c.ChangeSeries(ctx, 42, id, "mute"))
	ok, e := c.MarkEpisodes(ctx, item, codes)
	check(e)
	if ok {
		t.Fatal("muted alert")
	}
	check(c.ChangeSeries(ctx, 42, id, "resume"))
	ok, e = c.MarkEpisodes(ctx, item, codes)
	check(e)
	if !ok {
		t.Fatal("lost retry")
	}
	check(c.ChangeSeries(ctx, 42, id, "remove"))
	list, e = c.UserSeries(ctx, 42)
	check(e)
	if len(list) != 0 {
		t.Fatal("unfollow failed")
	}
	day := time.Now().UTC().Truncate(24 * time.Hour)
	check(c.RecordUsage(ctx, day, 42, "search", "example", "mal"))
	check(c.RecordUsage(ctx, day, 42, "file", "clip", ""))
	check(c.RecordUsage(ctx, day, 43, "search", "example", ""))
	check(c.SnapshotSupporters(ctx, day))
	u, e := c.UsageSince(ctx, day)
	check(e)
	if u.Users != 2 || u.Searches != 2 || u.Deliveries != 1 || u.Top[0].Name != "example" || u.Languages[0].Count != 1 {
		t.Fatal(u)
	}
	_, date, e := c.SupporterBaseline(ctx, day)
	check(e)
	if !date.Equal(day) {
		t.Fatal(date)
	}
	ok, e = c.InsertSuggestedAlias(ctx, "abc", "example")
	check(e)
	if !ok {
		t.Fatal("not added")
	}
	ok, e = c.InsertSuggestedAlias(ctx, "abc", "different")
	check(e)
	if ok {
		t.Fatal("overwrote existing alias")
	}
	check(c.RejectSuggestion(ctx, "abc|title"))
	ok, e = c.SuggestionRejected(ctx, "abc|title")
	check(e)
	if !ok {
		t.Fatal("rejection lost")
	}
}
