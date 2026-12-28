package core

import (
	"fmt"
	"strings"

	"github.com/Jisin0/autofilterbot/internal/functions"
	"github.com/PaulSonOfLars/gotgbot/v2"
)

// Copy the original media without rewriting its caption or caption entities.
// Report each destination independently so a partial failure is visible.
func publishPosterChannels(bot *gotgbot.Bot, chatID, messageID int64, keyboard gotgbot.InlineKeyboardMarkup) string {
	var status []string
	for _, name := range []string{"Cine_budd_y", "cinebuddy2nd"} {
		chat, err := functions.GetChatFromUsername(bot, name)
		if err != nil || chat.Type != "channel" {
			status = append(status, "⚠️ Could not find channel @"+name)
			continue
		}
		posted, err := bot.CopyMessage(chat.Id, chatID, messageID, &gotgbot.CopyMessageOpts{ReplyMarkup: keyboard})
		if err != nil {
			status = append(status, "⚠️ Posting unconfirmed in @"+name+". Check the channel and the bot’s Post Messages permission.")
			continue
		}
		if posted.MessageId == 0 {
			status = append(status, "⏳ Accepted by @"+name+". Link pending.")
			continue
		}
		status = append(status, fmt.Sprintf("✅ https://t.me/%s/%d", name, posted.MessageId))
	}
	return strings.Join(status, "\n")
}
