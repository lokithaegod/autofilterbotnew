package core

import (
	"context"
	"errors"
	"fmt"
	"regexp"
	"strconv"
	"strings"
	"time"

	"github.com/amarnathcjd/gogram"
)

const defaultAccountForwardDelay = 10 * time.Second

var accountFloodPattern = regexp.MustCompile(`(?:FLOOD_(?:PREMIUM_)?WAIT|SLOWMODE_WAIT)_([0-9]+)`)

type accountForwardWaitState struct {
	owner int64
}

type accountForwardWaitContextKey struct{}

func accountForwardDelay(value string) (time.Duration, error) {
	if value == "" {
		return defaultAccountForwardDelay, nil
	}
	seconds, err := strconv.ParseUint(value, 10, 31)
	if err != nil {
		return 0, fmt.Errorf("enter a nonnegative delay in seconds, such as delay=10")
	}
	return time.Duration(seconds) * time.Second, nil
}

func accountFloodDelay(err error) (time.Duration, bool) {
	if err == nil {
		return 0, false
	}
	var seconds int64
	var rpc *gogram.ErrResponseCode
	if errors.As(err, &rpc) && (strings.HasPrefix(rpc.Message, "FLOOD_WAIT_") || strings.HasPrefix(rpc.Message, "FLOOD_PREMIUM_WAIT_") || strings.HasPrefix(rpc.Message, "SLOWMODE_WAIT_")) {
		switch n := rpc.AdditionalInfo.(type) {
		case int:
			seconds = int64(n)
		case int64:
			seconds = n
		}
	}
	if seconds <= 0 {
		match := accountFloodPattern.FindStringSubmatch(err.Error())
		if len(match) == 2 {
			seconds, _ = strconv.ParseInt(match[1], 10, 32)
		}
	}
	if seconds <= 0 || seconds > int64((1<<63-1)/time.Second) {
		return 0, false
	}
	return time.Duration(seconds) * time.Second, true
}

func waitForAccountForward(ctx context.Context, until time.Time, reason string) error {
	if err := ctx.Err(); err != nil {
		return err
	}
	remaining := time.Until(until)
	if remaining <= 0 {
		return nil
	}
	forwardBatch.Lock()
	forwardBatch.waitUntil, forwardBatch.waitReason = until, reason
	forwardBatch.Unlock()
	defer func() {
		forwardBatch.Lock()
		forwardBatch.waitUntil, forwardBatch.waitReason = time.Time{}, ""
		forwardBatch.Unlock()
	}()
	timer := time.NewTimer(remaining)
	defer timer.Stop()
	select {
	case <-ctx.Done():
		return ctx.Err()
	case <-timer.C:
		return nil
	}
}
