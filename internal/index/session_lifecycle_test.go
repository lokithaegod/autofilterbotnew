package index

import (
	"context"
	"errors"
	"testing"
	"time"
)

func TestFailedClientIsStopped(t *testing.T) {
	for _, tc := range []struct {
		name   string
		login  func() error
		cancel bool
	}{
		{"unexpected response", func() error { panic("got invalid response type: *objects.ResPQ") }, false},
		{"connect error", func() error { return errors.New("failure") }, false},
		{"cooldown", func() error { return loginCooldown{time.Now().Add(time.Hour)} }, false},
		{"cancelled", func() error { return nil }, true},
		{"success", func() error { return nil }, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			ctx, cancel := context.WithCancel(context.Background())
			defer cancel()
			if tc.cancel {
				cancel()
			}
			stops := 0
			err := connectParticipant(ctx, tc.login, func() error { stops++; return nil })
			if tc.name == "success" {
				if err != nil || stops != 0 {
					t.Fatal(err, stops)
				}
				return
			}
			if err == nil || stops != 1 {
				t.Fatal(err, stops)
			}
			if tc.name == "cooldown" {
				if _, ok := err.(loginCooldown); !ok {
					t.Fatal("lost cooldown")
				}
			}
		})
	}
}
func TestPendingLoginRespectsDeadline(t *testing.T) {
	participantSession.Lock()
	participantSession.connecting = make(chan struct{})
	participantSession.Unlock()
	defer func() {
		participantSession.Lock()
		close(participantSession.connecting)
		participantSession.connecting = nil
		participantSession.Unlock()
	}()
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Millisecond)
	defer cancel()
	if _, err := participantClient(ctx, ""); !errors.Is(err, context.DeadlineExceeded) {
		t.Fatal(err)
	}
}
