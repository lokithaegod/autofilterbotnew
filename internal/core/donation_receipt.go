package core

import (
	"context"
	"crypto/sha256"
	"fmt"
	"regexp"
	"strings"
	"time"

	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
	"go.uber.org/zap"
)

func customerChatButton(userID int64, username string) gotgbot.InlineKeyboardButton {
	link := fmt.Sprintf("tg://user?id=%d", userID)
	if username != "" {
		link = "https://t.me/" + username
	}
	return gotgbot.InlineKeyboardButton{Text: "Chat with Customer", Url: link}
}

var receiptKeyPattern = regexp.MustCompile(`^photo_[a-f0-9]{24}$`)

func isDonationReceipt(msg *gotgbot.Message) bool {
	return msg.Chat.Type == "private" && msg.From != nil &&
		(len(msg.Photo) > 0 || (msg.Document != nil && strings.HasPrefix(msg.Document.MimeType, "image/")))
}

func SubmitDonationReceipt(bot *gotgbot.Bot, ctx *ext.Context) error {
	msg := ctx.Message
	work, cancel := context.WithTimeout(_app.Ctx, 8*time.Second)
	defer cancel()
	startedAt, err := _app.DB.DonationReceiptWindow(work, msg.From.Id, time.Now())
	if err != nil {
		return err
	}
	ref := strings.TrimSpace(msg.Caption)
	if !premiumReference.MatchString(ref) {
		if startedAt.IsZero() {
			if posterCandidate(msg, containsI64(_app.Admins, msg.From.Id)) {
				return sendMoviePoster(bot, msg)
			}
			return PrivateLastFile(bot, ctx)
		}
		var fileID string
		if len(msg.Photo) > 0 {
			fileID = msg.Photo[len(msg.Photo)-1].FileUniqueId
		} else {
			fileID = msg.Document.FileUniqueId
		}
		digest := sha256.Sum256([]byte(fileID))
		ref = fmt.Sprintf("photo_%x", digest[:12])
	}
	var media string
	if len(msg.Photo) > 0 {
		media = msg.Photo[len(msg.Photo)-1].FileId
	} else {
		media = msg.Document.FileId
	}
	ok, err := _app.DB.SubmitPremiumReceipt(work, msg.From.Id, ref, msg.From.Username, media, len(msg.Photo) == 0)
	if err != nil {
		return err
	}
	if !ok {
		_, err := msg.Reply(bot, "This screenshot is already in use or has been reviewed.", nil)
		return err
	}
	details := fmt.Sprintf("Donation receipt\nSubscriber ID: %d", msg.From.Id)
	details += "\nVerify the payment, then choose the highest eligible tier."
	keyboard := reviewButtons(ref, msg.From.Id, msg.From.Username)
	delivered := false
	for _, admin := range _app.Admins {
		_, err := bot.CopyMessage(admin, msg.Chat.Id, msg.MessageId, &gotgbot.CopyMessageOpts{
			Caption: &details, ReplyMarkup: keyboard,
		})
		if err != nil {
			_app.Log.Warn("donation screenshot delivery failed", zap.Int64("admin_id", admin), zap.Error(err))
		}
		delivered = delivered || err == nil
	}
	response := "Receipt submitted for review."
	if delivered && !startedAt.IsZero() {
		if err := _app.DB.FinishDonationReceipt(work, msg.From.Id, startedAt); err != nil {
			_app.Log.Warn("could not close receipt upload window", zap.Error(err))
		}
	}
	if !delivered {
		response = "The admin notification failed. Send the same screenshot again to retry."
	}
	var opts *gotgbot.SendMessageOpts
	if !delivered {
		opts = &gotgbot.SendMessageOpts{ReplyMarkup: premiumButtons(donationSupportButton())}
	}
	_, err = msg.Reply(bot, response, opts)
	return err
}
