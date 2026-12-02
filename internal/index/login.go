package index

import (
	"context"
	"fmt"
	"time"

	"github.com/PaulSonOfLars/gotgbot/v2"
	"go.uber.org/zap"
)

type telegramLoginGate struct {
	slot chan struct{}
	next time.Time
}

var indexLogin = telegramLoginGate{slot: make(chan struct{}, 1)}

type loginCooldown struct{ until time.Time }

func (e loginCooldown) Error() string {
	return fmt.Sprintf("Telegram rate-limited indexing login. Try again after %s IST.", e.until.In(time.FixedZone("IST", 19800)).Format("02 Jan 15:04:05"))
}

func (g *telegramLoginGate) login(ctx context.Context, now func() time.Time, login func() error) error {
	select {
	case g.slot <- struct{}{}:
		defer func() { <-g.slot }()
	case <-ctx.Done():
		return ctx.Err()
	}
	if err := ctx.Err(); err != nil {
		return err
	}
	if g.next.After(now()) {
		return loginCooldown{g.next}
	}
	err := login()
	if err != nil {
		if seconds, ok, parseErr := ParseMtProtoFloodwait(err); ok && parseErr == nil && seconds > 0 {
			g.next = now().Add(time.Duration(seconds) * time.Second)
			return loginCooldown{g.next}
		}
	}
	return err
}

func (o *Operation) pauseAfterFailure(text string) {
	if _, err := o.db.UpdateIndexOperation(o.ID, map[string]any{"is_paused": true}); err != nil {
		o.log.Warn("index: failed to pause operation", zap.String("pid", o.ID), zap.Error(err))
	}
	_, _ = o.bot.SendMessage(o.ProgressMessageChatID, text, &gotgbot.SendMessageOpts{
		ReplyMarkup: gotgbot.InlineKeyboardMarkup{InlineKeyboard: [][]gotgbot.InlineKeyboardButton{{o.ResumeButton()}}},
	})
}
