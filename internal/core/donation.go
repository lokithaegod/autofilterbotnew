package core

import (
	"bytes"
	"context"
	_ "embed"
	"fmt"
	"strings"
	"time"

	"github.com/Jisin0/autofilterbot/internal/functions"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
)

const donationRazorpayURL = "https://rzp.io/rzp/YXDgTNsm"

const donationReceiptStart = "submit_receipt"

const donationUPIID = "sonateappen@nyes"

const donationSupportURL = "https://t.me/Lo_ki_here"

func donationSupportButton() gotgbot.InlineKeyboardButton {
	return gotgbot.InlineKeyboardButton{Text: "Questions? Contact Admin", Url: donationSupportURL}
}

//go:embed donation-qr.png
var donationQR []byte

func Donate(bot *gotgbot.Bot, ctx *ext.Context) error {
	if callback := ctx.CallbackQuery; callback != nil {
		_, _ = callback.Answer(bot, nil)
		return sendDonationDetails(bot, callback.From.Id, "")
	}
	if ctx.Message == nil || ctx.Message.Chat.Type != "private" {
		return nil
	}
	return sendDonationDetails(bot, ctx.Message.Chat.Id, "")
}

func sendDonationDetails(bot *gotgbot.Bot, chatID int64, retryPayload string) error {
	_, err := sendDonationPost(bot, chatID, retryPayload, false)
	return err
}

func PublishDonation(bot *gotgbot.Bot, ctx *ext.Context) error {
	if !privateAdminOnly(bot, ctx) {
		return nil
	}
	args := ctx.Args()
	if len(args) != 2 {
		_, err := ctx.Message.Reply(bot, "Use /postdonation @Cine_budd_y or /postdonation @cinebuddy2nd.", nil)
		return err
	}
	channel := strings.TrimPrefix(args[1], "@")
	if !strings.EqualFold(channel, "Cine_budd_y") && !strings.EqualFold(channel, "cinebuddy2nd") {
		_, err := ctx.Message.Reply(bot, "Choose @Cine_budd_y or @cinebuddy2nd.", nil)
		return err
	}
	chat, err := functions.GetChatFromUsername(bot, channel)
	if err != nil || chat.Type != "channel" {
		_, err := ctx.Message.Reply(bot, "Could not find that channel. Add the bot as a channel admin with Post Messages permission, then retry.", nil)
		return err
	}
	post, err := sendDonationPost(bot, chat.Id, "", true)
	if err != nil {
		_, err := ctx.Message.Reply(bot, "Telegram could not publish the post. Check the bot’s Post Messages permission in @"+channel+".", nil)
		return err
	}
	_, err = ctx.Message.Reply(bot, fmt.Sprintf("Donation post published to @%s.\nhttps://t.me/%s/%d", channel, channel, post.MessageId), nil)
	return err
}

func sendDonationPost(bot *gotgbot.Bot, chatID int64, retryPayload string, channel bool) (*gotgbot.Message, error) {
	caption := "⭐ Support Cine Buddy with a donation\n\nThere is no minimum donation amount. Give whatever you can. Choose an amount to pay with Razorpay, or scan the Navi QR.\n\nUPI ID: " + donationUPIID + "\nPhone: 7907566586\n\nAfter donating, tap Submit Payment Screenshot and upload your receipt for review. Once approved, you get 30 days of access to the premium Malayalam muxed files."
	receipt := gotgbot.InlineKeyboardButton{Text: "Submit Payment Screenshot", CallbackData: "premium|receipt"}
	if channel {
		receipt.CallbackData = ""
		receipt.Url = "https://t.me/" + bot.Username + "?start=" + donationReceiptStart
	}
	buttons := gotgbot.InlineKeyboardMarkup{InlineKeyboard: [][]gotgbot.InlineKeyboardButton{
		{{Text: "Pay with Razorpay", Url: donationRazorpayURL}},
		{
			{Text: "₹1", Url: donationPageURL + "?method=razorpay&amount=1"},
			{Text: "₹5", Url: donationPageURL + "?method=razorpay&amount=5"},
			{Text: "₹10", Url: donationPageURL + "?method=razorpay&amount=10"},
			{Text: "₹50", Url: donationPageURL + "?method=razorpay&amount=50"},
		},
		{{Text: "Enter Your Amount", Url: donationRazorpayURL}},
		{receipt},
	}}
	if retryPayload != "" {
		caption = "🔒 This Malayalam muxed file is available to verified supporters.\n\n" + caption + "\n\nOnce your access is active, tap Open This File to get it."
		buttons.InlineKeyboard = append(buttons.InlineKeyboard, []gotgbot.InlineKeyboardButton{
			{Text: "Open This File", Url: "https://t.me/" + bot.Username + "?start=" + retryPayload},
		})
	}
	buttons.InlineKeyboard = append(buttons.InlineKeyboard, []gotgbot.InlineKeyboardButton{donationSupportButton()})
	image, format := currentDonationQR(_app.Ctx)
	post, err := bot.SendPhoto(chatID, gotgbot.InputFileByReader("donation-qr."+format, bytes.NewReader(image)), &gotgbot.SendPhotoOpts{Caption: caption, ReplyMarkup: buttons})
	if err == nil || channel {
		return post, err
	}
	return bot.SendMessage(chatID, caption, &gotgbot.SendMessageOpts{ReplyMarkup: buttons})
}

func currentDonationQR(ctx context.Context) ([]byte, string) {
	if _app != nil && _app.DB != nil {
		work, cancel := context.WithTimeout(ctx, 3*time.Second)
		defer cancel()
		image, format, err := _app.DB.DonationQR(work)
		if err == nil && len(image) > 0 && (format == "png" || format == "jpeg") {
			return image, format
		}
	}
	return donationQR, "png"
}
