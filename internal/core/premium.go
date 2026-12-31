package core

import (
	"context"
	"errors"
	"fmt"
	"os"
	"regexp"
	"strconv"
	"strings"
	"time"

	"github.com/Jisin0/autofilterbot/internal/database/mongo"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
)

func managePremium(bot *gotgbot.Bot, ctx *ext.Context) error {
	msg := ctx.Message
	if msg == nil || msg.From == nil || msg.Chat.Type != "private" {
		return nil
	}
	reply := func(text string) error {
		_, err := msg.Reply(bot, text, nil)
		return err
	}
	replyWithCodes := func(text string, codes []string) error {
		var response strings.Builder
		response.WriteString(text)
		for _, code := range codes {
			fmt.Fprintf(&response, "\n\n<code>/redeem %s</code>", code)
		}
		_, err := msg.Reply(bot, response.String(), &gotgbot.SendMessageOpts{ParseMode: gotgbot.ParseModeHTML})
		return err
	}
	work, cancel := context.WithTimeout(_app.Ctx, 8*time.Second)
	defer cancel()
	args := ctx.Args()
	command, _, _ := strings.Cut(strings.ToLower(args[0]), "@")
	now := time.Now()
	switch command {
	case "/premiumrequest":
		if len(args) != 2 || !premiumReference.MatchString(args[1]) {
			return reply("Send /premiumrequest followed by your 12-digit transaction reference.")
		}
		accepted, err := _app.DB.SubmitPremiumRequest(work, msg.From.Id, args[1], msg.From.Username)
		if err != nil {
			return err
		}
		if !accepted {
			return reply("This transaction reference cannot be submitted again.")
		}
		var delivered bool
		for _, admin := range _app.Admins {
			text := fmt.Sprintf("New Premium Request\nSubscriber: %s\nUPI reference: %s", msg.From.FirstName, args[1])
			_, err := bot.SendMessage(admin, text, &gotgbot.SendMessageOpts{
				ReplyMarkup: reviewButtons(args[1], msg.From.Id, msg.From.Username),
			})
			delivered = delivered || err == nil
		}
		if !delivered {
			return reply("Your request was saved, but the admin notification failed. Send the same command to retry.")
		}
		return reply("Request received. The admin will verify your payment.")
	case "/premiumcodes":
		if !privateAdminOnly(bot, ctx) {
			return nil
		}
		const maxBatch = 50
		const usage = "Usage: /premiumcodes 20. Enter a count from 1 to 50."
		if len(args) != 2 {
			return reply(usage)
		}
		count, err := strconv.Atoi(args[1])
		if err != nil || count < 1 || count > maxBatch {
			return reply(usage)
		}
		labels := make([]string, count)
		for i := range labels {
			labels[i] = fmt.Sprintf("Codemux%d", i+1)
		}
		codes, err := _app.DB.IssueShareablePremiumCodes(work, labels)
		if err != nil {
			return err
		}
		return replyWithCodes(fmt.Sprintf("Generated %d single-use codes. Send each command privately to one subscriber. Each code adds 30 days.", len(codes)), codes)
	case "/premiumcode":
		if !privateAdminOnly(bot, ctx) {
			return nil
		}
		if len(args) != 2 {
			return reply("Usage: /premiumcode Codemux1 or /premiumcode <subscriber Telegram user ID>")
		}
		if shareablePremiumLabel.MatchString(args[1]) {
			code, err := _app.DB.IssueShareablePremiumCode(work, args[1])
			if err != nil {
				return err
			}
			return replyWithCodes("One-time premium code. Send it privately to one subscriber. The first account to redeem it gets 30 days.", []string{code})
		}
		userID, err := strconv.ParseInt(args[1], 10, 64)
		if err != nil || userID <= 0 {
			return reply("Enter the subscriber’s numeric Telegram user ID.")
		}
		code, err := _app.DB.IssuePremiumCode(work, userID)
		if err != nil {
			return err
		}
		return replyWithCodes(fmt.Sprintf("One-time code for Telegram user %d. Send this privately to that subscriber.", userID), []string{code})
	case "/redeem":
		if len(args) != 2 {
			return reply("Usage: /redeem <premium code>")
		}
		var expiry time.Time
		var err error
		switch {
		case shareablePremiumCode.MatchString(args[1]):
			expiry, err = _app.DB.ClaimShareablePremiumCode(work, msg.From.Id, args[1], now)
		case len(args[1]) == 32:
			expiry, err = _app.DB.RedeemPremiumCode(work, msg.From.Id, strings.ToLower(args[1]), now)
		default:
			return reply("Usage: /redeem <premium code>")
		}
		if err != nil {
			return err
		}
		if expiry.IsZero() {
			return reply("This code is invalid, has been used, or belongs to a different Telegram account.")
		}
		return sendPremiumCard(bot, msg.Chat.Id, "Premium is active\nValid until "+premiumExpiryText(expiry), "PREMIUM_APPROVED_PHOTO", premiumActiveButtons())
	default:
		expiry, err := _app.DB.PremiumExpiry(work, msg.From.Id)
		if err != nil {
			return err
		}
		if !expiry.After(now) {
			return sendPremiumCard(bot, msg.Chat.Id, "Premium Membership\n\n"+premiumOfferText(), "PREMIUM_REQUEST_PHOTO",
				premiumButtons(gotgbot.InlineKeyboardButton{Text: "View payment options", CallbackData: "cmd:donate"}))
		}
		return sendPremiumCard(bot, msg.Chat.Id, "Premium is active\nValid until "+premiumExpiryText(expiry), "PREMIUM_APPROVED_PHOTO", premiumActiveButtons())
	}
}

func premiumExpiryText(expiry time.Time) string {
	return expiry.In(time.FixedZone("IST", (5*60+30)*60)).Format("02 Jan 2006 at 15:04 MST")
}

var shareablePremiumLabel = regexp.MustCompile(`(?i)^codemux[0-9]{1,9}$`)
var shareablePremiumCode = regexp.MustCompile(`(?i)^codemux[0-9]{1,9}-[a-z2-7]{13}$`)

var premiumReference = regexp.MustCompile(`^[0-9]{12}$`)

func premiumButtons(buttons ...gotgbot.InlineKeyboardButton) gotgbot.InlineKeyboardMarkup {
	rows := make([][]gotgbot.InlineKeyboardButton, 0, len(buttons))
	for _, button := range buttons {
		rows = append(rows, []gotgbot.InlineKeyboardButton{button})
	}
	return gotgbot.InlineKeyboardMarkup{InlineKeyboard: rows}
}

func sendPremiumCard(bot *gotgbot.Bot, chatID int64, caption, photoEnv string, buttons gotgbot.InlineKeyboardMarkup) error {
	if photo := strings.TrimSpace(os.Getenv(photoEnv)); photo != "" {
		if _, err := bot.SendPhoto(chatID, gotgbot.InputFileByID(photo), &gotgbot.SendPhotoOpts{
			Caption: caption, ReplyMarkup: buttons,
		}); err == nil {
			return nil
		}
	}
	_, err := bot.SendMessage(chatID, caption, &gotgbot.SendMessageOpts{ReplyMarkup: buttons})
	return err
}

func premiumRequestCallback(bot *gotgbot.Bot, ctx *ext.Context) error {
	cb := ctx.CallbackQuery
	if cb == nil || cb.Message == nil || cb.Message.GetChat().Type != "private" {
		return nil
	}
	parts := strings.Split(cb.Data, "|")
	if len(parts) == 2 && parts[1] == "search" {
		_, _ = cb.Answer(bot, nil)
		_, err := bot.SendMessage(cb.From.Id, "Send a movie or series name to search.", nil)
		return err
	}
	if len(parts) == 2 && (parts[1] == "request" || parts[1] == "receipt") {
		_, _ = cb.Answer(bot, nil)
		return openDonationReceipt(bot, cb.From.Id)
	}
	if len(parts) != 3 {
		return nil
	}
	if !privateAdminOnly(bot, ctx) || cb.From.Id != cb.Message.GetChat().Id {
		return nil
	}
	_, _ = cb.Answer(bot, nil)
	action, ref := parts[1], parts[2]
	if action == "keep" && mongo.IsReviewToken(ref) {
		_, _, _ = cb.Message.EditReplyMarkup(bot, &gotgbot.EditMessageReplyMarkupOpts{ReplyMarkup: premiumButtons(queueButton())})
		return paymentNotice(bot, cb.From.Id, "Rejection cancelled. No changes made.")
	}
	if action == "queue" || action == "view" || action == "reject" {
		return pendingAction(bot, ctx, action, ref)
	}
	if ref == demoRef {
		switch action {
		case "amount":
			return promptPayment(bot, cb.From.Id, ref, cb.Message.GetMessageId())
		case "decline":
			return paymentNotice(bot, cb.From.Id, "🧪 TEST · Declined. No changes made.")
		}
		return nil
	}
	if !premiumReference.MatchString(ref) && !receiptKeyPattern.MatchString(ref) && !mongo.IsReviewToken(ref) {
		return paymentAction(bot, ctx, action, ref)
	}
	days, valid := grantDays(action)
	if action == "amount" || valid && days > 0 {
		return promptPayment(bot, cb.From.Id, ref, cb.Message.GetMessageId())
	}
	if action != "decline" {
		return nil
	}
	return finishPayment(bot, ctx, paymentDraft{ref: ref})
}

func finishPayment(bot *gotgbot.Bot, ctx *ext.Context, d paymentDraft) error {
	cb := ctx.CallbackQuery
	if d.ref == demoRef {
		_, _, _ = cb.Message.EditReplyMarkup(bot, nil)
		return paymentNotice(bot, cb.From.Id, fmt.Sprintf("🧪 TEST · Approval simulated for %s · %d days. No premium changed.", amountLabel(d.review.Paise), d.days))
	}
	days := d.days
	d.review.Admin = cb.From.Id
	work, cancel := context.WithTimeout(_app.Ctx, 15*time.Second)
	defer cancel()
	approve := days > 0
	userID, expiry, payload, err := _app.DB.ResolvePremiumRequest(work, d.ref, days, time.Now(), d.review)
	if err != nil {
		_, sendErr := bot.SendMessage(cb.From.Id, "Could not confirm the decision. Reopen the original receipt to check.", nil)
		return sendErr
	}
	if userID == 0 {
		_, err := bot.SendMessage(cb.From.Id, "This request has already been handled.", nil)
		return err
	}
	status := "Premium request declined."
	if approve {
		status = fmt.Sprintf("✅ Premium is active · %d days added\nValid until %s", days, premiumExpiryText(expiry))
	}
	var deliveryErr error
	if approve {
		buttons := premiumActiveButtons()
		if payload != "" {
			buttons.InlineKeyboard = append([][]gotgbot.InlineKeyboardButton{{{
				Text: "Open Your File", Url: "https://t.me/" + bot.Username + "?start=" + payload,
			}}}, buttons.InlineKeyboard...)
		}
		deliveryErr = sendPremiumCard(bot, userID, status, "PREMIUM_APPROVED_PHOTO", buttons)
	} else {
		_, deliveryErr = bot.SendMessage(userID, status, &gotgbot.SendMessageOpts{ReplyMarkup: premiumButtons(donationSupportButton())})
	}
	chatButton := customerChatButton(userID, "")
	if message, ok := cb.Message.(*gotgbot.Message); ok && message.ReplyMarkup != nil {
		for _, row := range message.ReplyMarkup.InlineKeyboard {
			for _, button := range row {
				if button.Text == chatButton.Text && button.Url != "" {
					chatButton = button
				}
			}
		}
	}
	_, _, _ = cb.Message.EditReplyMarkup(bot, &gotgbot.EditMessageReplyMarkupOpts{ReplyMarkup: premiumButtons(chatButton)})
	if approve {
		status += fmt.Sprintf("\nUser %d · %s", userID, amountLabel(d.review.Paise))
		status += approvalRevenue(userID)
		_, _, _ = bot.EditMessageReplyMarkup(&gotgbot.EditMessageReplyMarkupOpts{ChatId: cb.From.Id, MessageId: d.original, ReplyMarkup: premiumButtons(chatButton)})
	}
	if deliveryErr != nil {
		status += "\nThe decision was saved, but Telegram could not notify the subscriber."
	}
	_, err = bot.SendMessage(cb.From.Id, status, &gotgbot.SendMessageOpts{ReplyMarkup: premiumButtons(queueButton())})
	return err
}

func premiumActiveButtons() gotgbot.InlineKeyboardMarkup {
	return premiumButtons(
		gotgbot.InlineKeyboardButton{Text: "Search Files", CallbackData: "premium|search"},
		renewButton(),
	)
}

func openDonationReceipt(bot *gotgbot.Bot, userID int64) error {
	work, cancel := context.WithTimeout(_app.Ctx, 8*time.Second)
	defer cancel()
	if err := _app.DB.BeginDonationReceipt(work, userID, time.Now()); err != nil {
		_, sendErr := bot.SendMessage(userID, "Could not start receipt upload. Please try again.", nil)
		return errors.Join(err, sendErr)
	}
	_, err := bot.SendMessage(userID, "Send your payment screenshot here. We’ll send it to an admin for review.", nil)
	return err
}
