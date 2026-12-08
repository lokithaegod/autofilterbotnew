package core

import (
	"fmt"
	"os"
	"strconv"
	"sync/atomic"
	"time"

	"github.com/Jisin0/autofilterbot/internal/index"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
)

var nextForceSubProbe atomic.Int64

// CheckForceSubDirect compares the two Telegram APIs for a diagnostic channel.
func CheckForceSubDirect(bot *gotgbot.Bot, ctx *ext.Context) error {
	m := ctx.Message
	if m == nil || m.Chat.Type != "private" || !_app.AuthAdmin(ctx) {
		return nil
	}
	args := ctx.Args()
	if len(args) != 2 {
		_, err := m.Reply(bot, "Usage: /checkfsubdirect <Telegram user ID>", nil)
		return err
	}
	userID, err := strconv.ParseInt(args[1], 10, 64)
	channels, configErr := parseAuthChannels(os.Getenv("AUTH_CHANNEL_DIAGNOSTIC"))
	if err != nil || userID <= 0 || configErr != nil || len(channels) != 1 {
		_, err := m.Reply(bot, "This check needs a valid Telegram user ID and one diagnostic channel.", nil)
		return err
	}
	now := time.Now()
	previous := nextForceSubProbe.Load()
	if previous > now.Unix() || !nextForceSubProbe.CompareAndSwap(previous, now.Add(30*time.Minute).Unix()) {
		_, err := m.Reply(bot, "A direct check was recently started. Wait before trying again.", nil)
		return err
	}
	channel := channels[0]
	_, err = m.Reply(bot, "Checking both Telegram APIs for the diagnostic channel…", nil)
	if err != nil {
		return err
	}
	go func() {
		hosted := "lookup failed"
		if member, err := channel.membership(bot, userID); err == nil {
			hosted = member.GetStatus()
		}
		direct, err := index.LookupChannelParticipant(_app.Ctx, bot.Token, channel.channelID, userID)
		if err != nil {
			direct = err.Error()
		}
		_, _ = m.Reply(bot, fmt.Sprintf("Channel %d\nHosted Bot API: %s\nDirect Telegram API: %s", channel.channelID, hosted, direct), nil)
	}()
	return nil
}
