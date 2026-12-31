package core

import (
	"context"
	"github.com/amarnathcjd/gogram"
	"github.com/amarnathcjd/gogram/telegram"
	"testing"
	"time"
)

func TestAccountForwardRead(t *testing.T) {
	n := 0
	page, e := readHistoryPage(context.Background(), func() (any, error) {
		n++
		if n == 1 {
			return nil, context.DeadlineExceeded
		}
		if n == 2 {
			return nil, nil
		}
		return &telegram.MessagesChannelMessages{Messages: []telegram.Message{&telegram.MessageEmpty{ID: 9}}}, nil
	}, func(d time.Duration, _ string) error {
		if d != time.Duration(n)*5*time.Second {
			t.Fatal(d)
		}
		return nil
	})
	if e != nil || len(page) != 1 || n != 3 {
		t.Fatal(e, n)
	}
	_, e = readHistoryPage(context.Background(), func() (any, error) { return nil, &gogram.ErrResponseCode{Code: 403} }, func(time.Duration, string) error { t.Fatal("retried permission denial"); return nil })
	if e == nil {
		t.Fatal("ignored permission denial")
	}
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	n = 0
	_, e = readHistoryPage(ctx, func() (any, error) { n++; return nil, context.DeadlineExceeded }, func(time.Duration, string) error { cancel(); return nil })
	if e != context.Canceled || n != 1 {
		t.Fatal(e, n)
	}
}
