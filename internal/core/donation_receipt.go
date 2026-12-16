package core

import (
	"context"
	"fmt"
	"strings"
	"time"

	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
)

func isDonationReceipt(msg *gotgbot.Message) bool {
	return msg.Chat.Type == "private" && msg.From != nil && len(msg.Photo) > 0 &&
		premiumReference.MatchString(strings.TrimSpace(msg.Caption))
}

func SubmitDonationReceipt(bot *gotgbot.Bot, ctx *ext.Context) error {
	msg := ctx.Message
	ref := strings.TrimSpace(msg.Caption)
	work, cancel := context.WithTimeout(_app.Ctx, 8*time.Second)
	defer cancel()
	ok, err := _app.DB.SubmitPremiumRequest(work, msg.From.Id, ref)
	if err != nil {
		return err
	}
	if !ok {
		_, err := msg.Reply(bot, "This transaction reference is already in use or has been reviewed.", nil)
		return err
	}
	details := fmt.Sprintf("Donation receipt\nSubscriber ID: %d\nUPI reference: %s", msg.From.Id, ref)
	keyboard := premiumButtons(
		gotgbot.InlineKeyboardButton{Text: "Approve 30 Days", CallbackData: "premium|approve|" + ref},
		gotgbot.InlineKeyboardButton{Text: "Decline", CallbackData: "premium|decline|" + ref},
	)
	delivered := false
	for _, admin := range _app.Admins {
		_, err := bot.CopyMessage(admin, msg.Chat.Id, msg.MessageId, &gotgbot.CopyMessageOpts{
			Caption: &details, ReplyMarkup: keyboard,
		})
		delivered = delivered || err == nil
	}
	response := "Receipt submitted for review."
	if !delivered {
		response = "Your receipt was saved for review, but the admin notification failed. Send the same receipt again to retry."
	}
	_, err = msg.Reply(bot, response, nil)
	return err
}
