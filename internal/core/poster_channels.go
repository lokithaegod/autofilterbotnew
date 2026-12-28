package core

import (
	"fmt"
	"strings"

	"github.com/Jisin0/autofilterbot/internal/functions"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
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

const posterPublishAction = "poster|publish"

func publishMoviePoster(bot *gotgbot.Bot, ctx *ext.Context) error {
	cb := ctx.CallbackQuery
	return confirmPoster(bot, cb, containsI64(_app.Admins, cb.From.Id))
}

func confirmPoster(bot *gotgbot.Bot, cb *gotgbot.CallbackQuery, admin bool) error {
	// Telegram updates decode to a Message value. Also accept the pointer
	// form used by internally constructed callbacks, never inaccessible messages.
	var m *gotgbot.Message
	switch msg := cb.Message.(type) {
	case gotgbot.Message:
		m = &msg
	case *gotgbot.Message:
		m = msg
	}
	if !admin || m == nil || m.Chat.Type != "private" || m.Chat.Id != cb.From.Id || m.From == nil || m.From.Id != bot.Id || cb.Data != posterPublishAction || m.ReplyMarkup == nil {
		_, err := cb.Answer(bot, &gotgbot.AnswerCallbackQueryOpts{Text: "Use your private admin preview.", ShowAlert: true})
		return err
	}
	rows := m.ReplyMarkup.InlineKeyboard
	token := posterToken(m.Caption)
	if token == "" || len(rows) != 2 || len(rows[1]) != 1 || rows[1][0].CallbackData != posterPublishAction {
		_, err := cb.Answer(bot, &gotgbot.AnswerCallbackQueryOpts{Text: "Preview unavailable. Please resend the poster."})
		return err
	}
	keyboard := posterKeyboard(bot.Username, token)
	// Consume the button before posting. A repeated edit of the same markup
	// fails, so even a second tap with stale callback data cannot repost.
	_, _, err := bot.EditMessageReplyMarkup(&gotgbot.EditMessageReplyMarkupOpts{ChatId: m.Chat.Id, MessageId: m.MessageId, ReplyMarkup: keyboard})
	if err != nil {
		_, err = cb.Answer(bot, &gotgbot.AnswerCallbackQueryOpts{Text: "Already handled or unable to update preview. Check the channels before retrying.", ShowAlert: true})
		return err
	}
	_, _ = cb.Answer(bot, &gotgbot.AnswerCallbackQueryOpts{Text: "Publishing to both channels…"})
	status := publishPosterChannels(bot, m.Chat.Id, m.MessageId, keyboard)
	_, err = m.Reply(bot, status, &gotgbot.SendMessageOpts{LinkPreviewOptions: &gotgbot.LinkPreviewOptions{IsDisabled: true}})
	return err
}
