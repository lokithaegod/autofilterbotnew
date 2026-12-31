package core

import (
	"context"
	"os"
	"strconv"
	"strings"
	"time"

	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
)

func TestNotifyCommand(bot *gotgbot.Bot, ctx *ext.Context) error {
	return testReadyNotification(bot, ctx.Message)
}

func SendUserCommand(bot *gotgbot.Bot, ctx *ext.Context) error {
	m := ctx.Message
	admin := requestOwner(m)
	if admin <= 0 || m.Chat.Type != "private" || admin != m.Chat.Id || !containsI64(_app.Admins, admin) || m.ViaBot != nil {
		return nil
	}
	work, cancel := context.WithTimeout(_app.Ctx, 20*time.Second)
	defer cancel()
	reply := func(s string) error { _, err := bot.SendMessageWithContext(work, admin, s, nil); return err }
	const usage = "Use /senduser USER_ID message or reply to a message with /senduser USER_ID."
	args := ctx.Args()
	if len(args) < 2 {
		return reply(usage)
	}
	id, err := strconv.ParseInt(args[1], 10, 64)
	if err != nil || id <= 0 || strconv.FormatInt(id, 10) != args[1] {
		return reply(usage)
	}
	body := strings.TrimSpace(strings.TrimPrefix(strings.TrimSpace(strings.TrimPrefix(m.Text, args[0])), args[1]))
	source := m.ReplyToMessage
	if body == "" && (source == nil || source.Chat.Id != admin || source.MessageId <= 0 || source.HasProtectedContent) {
		return reply(usage)
	}
	user, e := _app.DB.GetUser(id)
	if e != nil || user == nil || user.UserId != id {
		return reply("No registered user found for that ID. Nothing sent.")
	}
	if blocked, e := _app.DB.IsUserBlocked(id); e != nil || blocked {
		return reply("Recipient unavailable. Nothing sent.")
	}
	if body != "" {
		_, err = bot.SendMessageWithContext(work, id, body, nil)
	} else {
		// Copy the content only. Never forward private admin keyboards.
		_, err = bot.CopyMessageWithContext(work, id, admin, source.MessageId, nil)
	}
	if err != nil {
		return reply("Telegram did not confirm delivery. Check the recipient before retrying.")
	}
	return reply("✅ Sent to " + args[1] + ".")
}

// One requested production smoke test. Claim before sending so a restart
// cannot replay a successful or ambiguous Telegram call.
func ownerReleaseTest(ctx context.Context, bot *gotgbot.Bot, id int64, now time.Time) {
	if os.Getenv("RENDER_SERVICE_ID") != "srv-dc0r1767bikc73bktnf0" || !strings.EqualFold(bot.Username, "AutofilterMGbot") || now.After(time.Date(2026, 12, 31, 4, 0, 0, 0, time.UTC)) || id <= 0 || id != importOwner.Load() || !containsI64(_app.Admins, id) {
		return
	}
	const key = "owner-download-preview-20261231"
	claimed, err := _app.DB.ClaimImportReport(ctx, key, time.Now())
	if err != nil || !claimed {
		return
	}
	if err = _app.DB.FinishImportReport(ctx, key); err != nil {
		return
	}
	if err = sendTestFile(ctx, bot, id); err != nil {
		_app.Log.Warn("owner download preview not confirmed")
		return
	}
	_app.Log.Info("owner download preview accepted by Telegram")
}
