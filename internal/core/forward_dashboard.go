package core

import (
	"context"
	"fmt"
	"strings"
	"time"

	"github.com/Jisin0/autofilterbot/internal/functions"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
)

type transferStats struct {
	jobLease                                              string
	done                                                  chan struct{}
	token                                                 string
	total, scanned, base, duplicates, unavailable, failed int64
	started, pausedAt                                     time.Time
	pause                                                 chan struct{}
}

func newTransfer(total int64) transferStats {
	return transferStats{token: functions.RandString(12), total: total, started: time.Now()}
}

func transferGate(ctx context.Context) error {
	for {
		forwardBatch.Lock()
		pause := forwardBatch.stats.pause
		forwardBatch.Unlock()
		if pause == nil {
			return ctx.Err()
		}
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-pause:
		}
	}
}

func transferUpdate(scanned, duplicates, unavailable int64) {
	forwardBatch.Lock()
	defer forwardBatch.Unlock()
	s := &forwardBatch.stats
	s.scanned = min(scanned, s.total)
	s.duplicates = duplicates
	s.unavailable = unavailable
}

func failedTransfer(n int64) {
	forwardBatch.Lock()
	forwardBatch.stats.failed += n
	forwardBatch.Unlock()
}

func (s transferStats) summary(copied int64, now, until time.Time, reason string) string {
	state := "Running"
	if s.pause != nil {
		state = "Paused"
		now = s.pausedAt
	}
	pct := 100 * float64(s.scanned) / float64(max(1, s.total))
	text := fmt.Sprintf("📤 %s · %.1f%%\nScanned IDs: %d / %d\nConfirmed: %d\nThis run · duplicates: %d · unavailable: %d · failed/unconfirmed: %d", state, pct, s.scanned, s.total, copied, s.duplicates, s.unavailable, s.failed)
	if remaining := until.Sub(time.Now()); remaining > 0 {
		text += fmt.Sprintf("\n%s · %s remaining", reason, remaining.Round(time.Second))
	}
	if done := s.scanned - s.base; done > 0 && s.pause == nil && s.scanned < s.total {
		eta := time.Duration(float64(now.Sub(s.started)) * float64(s.total-s.scanned) / float64(done))
		if eta > 0 {
			text += "\nEstimated time left: " + eta.Round(time.Second).String()
		}
	}
	return text
}

func forwardPanel(mode, token string) (string, inlineRows) {
	forwardBatch.Lock()
	defer forwardBatch.Unlock()
	s := &forwardBatch.stats
	if token != "" && token != s.token {
		return "Old dashboard. Use /forwardstatus.", nil
	}
	if forwardBatch.cancel == nil {
		if s.token == "" {
			return "No channel copy is running.", nil
		}
		return fmt.Sprintf("Last transfer · stopped or finished\nScanned IDs: %d / %d · Confirmed: %d\nThis run · duplicates: %d · unavailable: %d · failed/unconfirmed: %d", s.scanned, s.total, forwardBatch.copied, s.duplicates, s.unavailable, s.failed), nil
	}
	if s.jobLease != "" && (mode == "pause" || mode == "resume" || mode == "stop") {
		ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		if err := _app.DB.ForwardJobAction(ctx, forwardJobKey(_app.Bot), s.jobLease, mode); err != nil {
			return "Could not save this action. Check /forwardstatus and try again.", nil
		}
	}
	switch mode {
	case "stop":
		forwardBatch.cancel()
		return "Stopping the channel copy.", nil
	case "pause":
		if s.pause == nil {
			s.pause = make(chan struct{})
			s.pausedAt = time.Now()
		}
	case "resume":
		if s.pause != nil {
			close(s.pause)
			s.pause = nil
			s.started = s.started.Add(time.Since(s.pausedAt))
		}
	}
	btn := func(label, op string) inlineButton { return action(label, "xfer|"+s.token+"|"+op) }
	toggle := btn("⏸ Pause", "pause")
	if s.pause != nil {
		toggle = btn("▶ Resume", "resume")
	}
	return s.summary(forwardBatch.copied, time.Now(), forwardBatch.waitUntil, forwardBatch.waitReason), inlineRows{{toggle, btn("Refresh", "status"), btn("Stop", "stop")}}
}

func ForwardBatchControl(bot *gotgbot.Bot, ctx *ext.Context) error {
	if !privateAdminOnly(bot, ctx) {
		return nil
	}
	if c := ctx.CallbackQuery; c != nil {
		parts := strings.Split(c.Data, "|")
		if len(parts) != 3 || parts[1] == "" || c.Message == nil {
			return nil
		}
		text, rows := forwardPanel(parts[2], parts[1])
		_, _ = c.Answer(bot, nil)
		opts := &gotgbot.EditMessageTextOpts{}
		if len(rows) > 0 {
			opts.ReplyMarkup = gotgbot.InlineKeyboardMarkup{InlineKeyboard: rows}
		}
		_, _, err := c.Message.EditText(bot, text, opts)
		if err != nil && strings.Contains(err.Error(), "message is not modified") {
			return nil
		}
		return err
	}
	mode := strings.TrimPrefix(strings.Split(ctx.Args()[0], "@")[0], "/forward")
	text, rows := forwardPanel(mode, "")
	return sendPanel(bot, ctx.EffectiveChat.Id, text, rows)
}
