package core

import (
	"bytes"
	"context"
	_ "embed"
	"time"

	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
)

const donationUPIID = "sonateappen@nyes"

const donationSupportURL = "https://t.me/Lo_ki_here"

func donationSupportButton() gotgbot.InlineKeyboardButton {
	return gotgbot.InlineKeyboardButton{Text: "Questions? Contact Admin", Url: donationSupportURL}
}

//go:embed donation-qr.png
var donationQR []byte

func Donate(bot *gotgbot.Bot, ctx *ext.Context) error {
	if ctx.Message == nil || ctx.Message.Chat.Type != "private" {
		return nil
	}
	return sendDonationDetails(bot, ctx.Message.Chat.Id, "")
}

func sendDonationDetails(bot *gotgbot.Bot, chatID int64, retryPayload string) error {
	caption := "⭐ Support Cine Buddy with a donation\n\nThere is no minimum donation amount. Give whatever you can. Choose an amount below to pay with UPI.\n\nUPI ID: " + donationUPIID + "\nPhone: 7907566586\n\nAfter donating, submit your receipt for review. Once approved, you get 30 days of access to the premium Malayalam muxed files."
	buttons := gotgbot.InlineKeyboardMarkup{InlineKeyboard: [][]gotgbot.InlineKeyboardButton{
		{
			{Text: "₹1", Url: donationPageURL + "?amount=1"},
			{Text: "₹5", Url: donationPageURL + "?amount=5"},
			{Text: "₹10", Url: donationPageURL + "?amount=10"},
			{Text: "₹50", Url: donationPageURL + "?amount=50"},
		},
		{{Text: "Enter Your Amount", Url: donationPageURL}},
		{{Text: "Submit Payment Screenshot", CallbackData: "premium|receipt"}},
	}}
	if retryPayload != "" {
		caption = "🔒 This Malayalam muxed file is available to verified supporters.\n\n" + caption + "\n\nOnce your access is active, tap Open This File to get it."
		buttons.InlineKeyboard = append(buttons.InlineKeyboard, []gotgbot.InlineKeyboardButton{
			{Text: "Open This File", Url: "https://t.me/" + bot.Username + "?start=" + retryPayload},
		})
	}
	buttons.InlineKeyboard = append(buttons.InlineKeyboard, []gotgbot.InlineKeyboardButton{donationSupportButton()})
	work, cancel := context.WithTimeout(_app.Ctx, 3*time.Second)
	defer cancel()
	image, format, _ := _app.DB.DonationQR(work)
	if len(image) == 0 {
		image, format = donationQR, "png"
	}
	_, err := bot.SendPhoto(chatID, gotgbot.InputFileByReader("donation-qr."+format, bytes.NewReader(image)), &gotgbot.SendPhotoOpts{Caption: caption, ReplyMarkup: buttons})
	if err == nil {
		return nil
	}
	_, err = bot.SendMessage(chatID, caption, &gotgbot.SendMessageOpts{ReplyMarkup: buttons})
	return err
}
