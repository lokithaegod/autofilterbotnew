package core

import (
	"context"
	"time"
)

var botIST = time.FixedZone("IST", 5*60*60+30*60)

func availabilityHours(now time.Time) bool {
	hour := now.In(botIST).Hour()
	return hour >= 7 || hour < 1
}

func waitUntilOnline(ctx context.Context, now time.Time) error {
	if availabilityHours(now) {
		return ctx.Err()
	}
	local := now.In(botIST)
	wake := time.Date(local.Year(), local.Month(), local.Day(), 7, 0, 0, 0, botIST)
	timer := time.NewTimer(wake.Sub(now))
	defer timer.Stop()
	select {
	case <-ctx.Done():
		return ctx.Err()
	case <-timer.C:
		return ctx.Err()
	}
}
