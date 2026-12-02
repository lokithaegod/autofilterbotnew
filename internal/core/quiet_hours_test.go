package core

import (
	"context"
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

func TestQuietHoursBlockPollingUntilWakeOrCancellation(t *testing.T) {
	quiet := time.Date(2026, 12, 2, 6, 42, 0, 0, botIST)
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	if err := waitUntilOnline(ctx, quiet); !errors.Is(err, context.Canceled) {
		t.Fatalf("canceling a quiet-hours poll should stop the wait, got %v", err)
	}
	wake := time.Date(2026, 12, 2, 7, 0, 0, 0, botIST)
	if err := waitUntilOnline(context.Background(), wake.Add(-time.Millisecond)); err != nil {
		t.Fatal(err)
	}
	if !availabilityHours(wake) || availabilityHours(quiet) {
		t.Fatal("quiet hours should end at 07:00 IST")
	}
}

func TestHealthReportsScheduledPause(t *testing.T) {
	req := httptest.NewRequest(http.MethodGet, "/healthz", nil)
	w := httptest.NewRecorder()
	serveHealthAt(w, req, time.Date(2026, 12, 2, 1, 0, 0, 0, botIST))
	if w.Code != http.StatusServiceUnavailable || !strings.Contains(w.Body.String(), "paused for quiet hours") {
		t.Fatalf("unexpected quiet-hours response: %d %q", w.Code, w.Body.String())
	}
}
