package core

import (
	"context"
	"errors"
	"github.com/Jisin0/autofilterbot/internal/database/mongo"
	"github.com/amarnathcjd/gogram/telegram"
	"strings"
	"testing"
	"time"
)

func TestImportBorrowDrain(t *testing.T) {
	var s importSession
	c := &telegram.Client{}
	release := s.publish(context.Background(), c, 24)
	started := make(chan struct{})
	done := make(chan error, 1)
	go func() {
		_, e := s.borrow(context.Background(), func(ctx context.Context, got *telegram.Client, id int64) error {
			close(started)
			if got != c || id != 24 {
				return errors.New("wrong account")
			}
			<-ctx.Done()
			return ctx.Err()
		})
		done <- e
	}()
	<-started
	release()
	if e := <-done; e != context.Canceled {
		t.Fatal(e)
	}
	if ok, _ := s.borrow(context.Background(), nil); ok {
		t.Fatal("closed client borrowed")
	}
}
func TestImportFloodLane(t *testing.T) {
	l := &accountLane{slot: make(chan struct{}, 1)}
	fn := func() (int, error) { return 1, errors.New("FLOOD_WAIT_12") }
	if _, e := laneCall(context.Background(), l, fn); runOutcome(0, 0, e) != "waiting" {
		t.Fatal(e)
	}
	if _, e := laneCall(context.Background(), l, fn); e != errImportWait {
		t.Fatal(e)
	}
	if time.Until(l.deadline(context.Background())) < 10*time.Second {
		t.Fatal("lost wait")
	}
	if runOutcome(0, 0, errImportBusy) != "waiting" || runOutcome(0, 0, errors.New("permissions")) != "failed" {
		t.Fatal("bad retry")
	}
	l.until = time.Time{}
	ctx, cancel := context.WithCancel(context.Background())
	l.slot <- struct{}{}
	cancel()
	if _, e := laneCall(ctx, l, fn); e != context.Canceled {
		t.Fatal(e)
	}
	<-l.slot
}
func TestImportQueueDisplay(t *testing.T) {
	now := time.Now()
	rows := make([]mongo.PendingImport, 11)
	for i, s := range []string{"waiting", "checking", "failed"} {
		rows[i] = mongo.PendingImport{Stage: s, Retry: now.Add(time.Minute), Failed: s == "failed", RequestTitle: mongo.RequestTitle{Title: "test title"}}
	}
	msg, k := queueView(rows, 0, now)
	for _, v := range []string{"test title", "Queued", "Waiting for Telegram", "Checking", "Retry after"} {
		if !strings.Contains(msg, v) {
			t.Fatal(msg)
		}
	}
	for _, row := range k.InlineKeyboard {
		for _, b := range row {
			if !importActions.MatchString(b.CallbackData) {
				t.Fatal(b)
			}
		}
	}
}
