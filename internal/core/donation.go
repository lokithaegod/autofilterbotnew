package core

import (
	"bytes"
	_ "embed"

	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
)

//go:embed donation-qr.png
var donationQR []byte

func Donate(bot *gotgbot.Bot, ctx *ext.Context) error {
	if ctx.Message == nil || ctx.Message.Chat.Type != "private" {
		return nil
	}
	const caption = "Support Cine Buddy\n\nDonations are optional. They do not unlock premium or change your access to files.\n\nUPI ID: cinebuddy@naviaxis\nPhone: 7907566586\n\nIf you donate, send your receipt privately to @Lo_ki_here."
	buttons := gotgbot.InlineKeyboardMarkup{InlineKeyboard: [][]gotgbot.InlineKeyboardButton{{
		{Text: "Send Proof to @Lo_ki_here", Url: "https://t.me/Lo_ki_here"},
	}}}
	_, err := bot.SendPhoto(ctx.Message.Chat.Id, gotgbot.InputFileByReader("donation-qr.png", bytes.NewReader(donationQR)), &gotgbot.SendPhotoOpts{Caption: caption, ReplyMarkup: buttons})
	if err == nil {
		return nil
	}
	_, err = ctx.Message.Reply(bot, caption, &gotgbot.SendMessageOpts{ReplyMarkup: buttons})
	return err
}
