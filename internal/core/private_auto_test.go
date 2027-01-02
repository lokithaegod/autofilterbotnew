package core

import (
	"context"
	"github.com/Jisin0/autofilterbot/internal/app"
	"github.com/Jisin0/autofilterbot/internal/database/mongo"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"go.mongodb.org/mongo-driver/bson/primitive"
	"go.uber.org/zap"
	"os"
	"strings"
	"testing"
	"time"
)

func TestAutoPrivateRequest(t *testing.T) {
	if os.Getenv("REQUEST_TEST_MONGO") != "1" {
		t.Skip("requires isolated MongoDB")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	log := zap.NewNop()
	db, err := mongo.NewClient(ctx, "mongodb://127.0.0.1:27189", log, mongo.NewClientOpts{DatabaseName: "test_auto_" + primitive.NewObjectID().Hex()})
	if err != nil {
		t.Fatal(err)
	}
	defer db.Shutdown()
	old := _app
	ready := importReady.Swap(true)
	defer func() { _app = old; importReady.Store(ready) }()
	_app = &Core{App: app.App{DB: db, Log: log}, Ctx: ctx}
	now := time.Now()
	var q mongo.RequestTitle
	for _, id := range []int64{101, 101, 102} {
		m := &gotgbot.Message{From: &gotgbot.User{Id: id}, Chat: gotgbot.Chat{Id: id, Type: "private"}, Text: "Hello 2007"}
		var ok bool
		q, ok = privateTitle(m, parseMovieSearch("hello 2007"))
		if !ok || !strings.Contains(queuePrivateMiss(ctx, m, q), "Queued") {
			t.Fatal("missing automatic request")
		}
		if err := db.RecordMiss(ctx, q, id, requestDay(now), now); err != nil {
			t.Fatal(err)
		}
	}
	if n, e := db.ImportPending(ctx, time.Now()); e != nil || n != 1 {
		t.Fatal(n, e)
	}
	got, e := db.ClaimImport(ctx, now.Add(-time.Hour), time.Now(), time.Minute)
	if e != nil || importQuery(got.Title, got.Year, got.Audio) != "hello 2007" {
		t.Fatal(got, e)
	}
	for i := 0; i < 2; i++ {
		if ok, e := db.FlagAdminRequest(ctx, q, time.Now()); e != nil || !ok {
			t.Fatal(ok, e)
		}
	}
	if n, e := db.ImportPending(ctx, time.Now()); e != nil || n != 0 {
		t.Fatal("extra import", n, e)
	}
	report, e := db.RequestStats(ctx, requestDay(now), now.Add(time.Hour), "")
	if e != nil || len(report.Rows) != 1 || !report.Rows[0].Item.AdminReview || report.Rows[0].Users != 2 {
		t.Fatal(report, e)
	}
	report.Rows = append(report.Rows, mongo.RequestRow{Users: 9, Item: mongo.RequestTitle{Title: "another", Status: mongo.Pending}})
	if rows := requestRows(report.Rows, "pending"); len(rows) != 2 || !rows[0].Item.AdminReview {
		t.Fatal(rows)
	}
	if n, e := db.ReadyImports(ctx, []string{"hello"}, "example", func(a mongo.AvailabilityAlert) bool { return a.Year == "2007" }); e != nil || n != 2 {
		t.Fatal("wrong watches", n, e)
	}
	if ok, e := db.SetRequestStatus(ctx, got.ID, mongo.Pending, mongo.Fulfilled, time.Now()); e != nil || !ok {
		t.Fatal(e)
	}
	if ok, e := db.FlagAdminRequest(ctx, q, time.Now()); e != nil || ok {
		t.Fatal("stale request", e)
	}
}

func TestHelloRetry(t *testing.T) {
	if os.Getenv("REQUEST_TEST_MONGO") != "1" {
		t.Skip("isolated MongoDB required")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	db, err := mongo.NewClient(ctx, "mongodb://127.0.0.1:27189", zap.NewNop(), mongo.NewClientOpts{DatabaseName: "test_retry_" + primitive.NewObjectID().Hex()})
	if err != nil {
		t.Fatal(err)
	}
	defer db.Shutdown()
	now := time.Now()
	q := mongo.RequestTitle{Title: "hello", Year: "2007"}
	if err = db.QueueImport(ctx, q, now); err != nil {
		t.Fatal(err)
	}
	claim := func() mongo.RequestTitle {
		v, e := db.ClaimImport(ctx, now.Add(-24*time.Hour), now, time.Hour)
		if e != nil || v.Title != "hello" || v.Year != "2007" {
			t.Fatal(v, e)
		}
		return v
	}
	v := claim()
	if ok, e := db.RetryHelloOnce(ctx, now); ok || e != nil {
		t.Fatal("active lease", e)
	}
	if err = db.ImportFinished(ctx, v.ID, "added", now); err != nil {
		t.Fatal(err)
	}
	if err = db.QueueImport(ctx, mongo.RequestTitle{Title: "other"}, now.Add(-time.Minute)); err != nil {
		t.Fatal(err)
	}
	if ok, e := db.RetryHelloOnce(ctx, now); !ok || e != nil {
		t.Fatal("schedule", e)
	}
	claim()
	if err = db.ImportFinished(ctx, v.ID, "added", now); err != nil {
		t.Fatal(err)
	}
	if ok, e := db.RetryHelloOnce(ctx, now); ok || e != nil {
		t.Fatal("replay", e)
	}
}
