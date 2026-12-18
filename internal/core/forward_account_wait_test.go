package core

import (
	"context"
	"errors"
	"fmt"
	"testing"
	"time"

	"github.com/amarnathcjd/gogram"
)

func TestAccountForwardDelay(t *testing.T) {
	for _, tc := range []struct {
		value   string
		want    time.Duration
		invalid bool
	}{
		{"", 10 * time.Second, false},
		{"25", 25 * time.Second, false},
		{"0", 0, false},
		{"-1", 0, true},
	} {
		delay, err := accountForwardDelay(tc.value)
		if delay != tc.want || (err != nil) != tc.invalid {
			t.Errorf("delay %q: got %s, %v", tc.value, delay, err)
		}
	}
}

func TestAccountFloodDelay(t *testing.T) {
	for _, tc := range []struct {
		err  error
		want time.Duration
	}{
		{fmt.Errorf("wrapped: %w", &gogram.ErrResponseCode{Code: 420, Message: "FLOOD_WAIT_X", AdditionalInfo: 3601}), 3601 * time.Second},
		{&gogram.ErrResponseCode{Code: 420, Message: "FLOOD_PREMIUM_WAIT_X", AdditionalInfo: 55}, 55 * time.Second},
		{errors.New("SLOWMODE_WAIT_22"), 22 * time.Second},
		{errors.New("FLOOD_WAIT_X"), 0},
		{errors.New("CHAT_WRITE_FORBIDDEN"), 0},
	} {
		delay, ok := accountFloodDelay(tc.err)
		if delay != tc.want || ok != (tc.want > 0) {
			t.Errorf("error %v: got %s, %t", tc.err, delay, ok)
		}
	}
}

func TestAccountForwardWaitCancels(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	done := make(chan error, 1)
	go func() { done <- waitForAccountForward(ctx, time.Now().Add(time.Hour), "Telegram FloodWait") }()
	deadline := time.After(time.Second)
	tick := time.NewTicker(time.Millisecond)
	defer tick.Stop()
	for {
		forwardBatch.Lock()
		waiting := forwardBatch.waitReason == "Telegram FloodWait" && time.Until(forwardBatch.waitUntil) > 0
		forwardBatch.Unlock()
		if waiting {
			break
		}
		select {
		case <-deadline:
			t.Fatal("wait was not published")
		case <-tick.C:
		}
	}
	cancel()
	select {
	case err := <-done:
		if !errors.Is(err, context.Canceled) {
			t.Fatalf("expected cancellation, got %v", err)
		}
	case <-time.After(time.Second):
		t.Fatal("wait did not stop")
	}
	forwardBatch.Lock()
	defer forwardBatch.Unlock()
	if !forwardBatch.waitUntil.IsZero() {
		t.Fatal("wait status was not cleared")
	}
}
