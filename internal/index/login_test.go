package index

import (
	"context"
	"errors"
	"testing"
	"time"
)

func TestLoginCooldownAppliesToOtherJobs(t *testing.T) {
	gate := telegramLoginGate{slot: make(chan struct{}, 1)}
	now := time.Date(2026, 12, 2, 12, 40, 0, 0, time.UTC)
	clock := func() time.Time { return now }
	var cooldown loginCooldown
	err := gate.login(context.Background(), clock, func() error {
		return errors.New("sending AuthImportBotAuthorization: [FLOOD_WAIT_X] A wait of 3535 seconds is required")
	})
	if !errors.As(err, &cooldown) || !cooldown.until.Equal(now.Add(3535*time.Second)) {
		t.Fatalf("expected Telegram cooldown, got %v", err)
	}
	err = gate.login(context.Background(), clock, func() error {
		t.Fatal("another job attempted login during Telegram cooldown")
		return nil
	})
	if !errors.As(err, &cooldown) {
		t.Fatalf("expected shared cooldown, got %v", err)
	}
	now = now.Add(time.Hour)
	if err := gate.login(context.Background(), clock, func() error { return nil }); err != nil {
		t.Fatalf("login should resume after cooldown: %v", err)
	}
}
