package core

import (
	"context"
	"fmt"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/Jisin0/autofilterbot/internal/database/mongo"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
	"go.mongodb.org/mongo-driver/bson/primitive"
)

const paymentPrompt = "Enter the verified payment in rupees"

const demoRef = "testpayment"
const demoPrompt = "🧪 TEST · " + paymentPrompt

func sendDemoReceipt(bot *gotgbot.Bot, id int64) error {
	_, err := bot.SendMessage(id, "🧪 TEST · Sample ₹50 receipt\nTry entering 50 for 90 days. No payment is needed. All decisions are simulated.", &gotgbot.SendMessageOpts{ReplyMarkup: premiumButtons(
		gotgbot.InlineKeyboardButton{Text: "💳 Enter verified amount", CallbackData: "premium|amount|" + demoRef},
		gotgbot.InlineKeyboardButton{Text: "Decline", CallbackData: "premium|decline|" + demoRef})})
	return err
}

// Private Telegram user IDs are positive. Keep the simulation in a separate slot.
func draftSlot(id int64, demo bool) int64 {
	if demo {
		return -id
	}
	return id
}

var amountPattern = regexp.MustCompile(`^[0-9]{1,8}(\.[0-9]{1,2})?$`)

func paymentAmount(text string) (int64, int) {
	value := strings.TrimSpace(strings.TrimPrefix(strings.TrimSpace(text), "₹"))
	if !amountPattern.MatchString(value) {
		return 0, 0
	}
	whole, frac, _ := strings.Cut(value, ".")
	paise, _ := strconv.ParseInt(whole+(frac + "00")[:2], 10, 64)
	if paise < 100 {
		return 0, 0
	}
	days := 30
	for _, tier := range supportTiers {
		if paise >= int64(tier.minAmount)*100 {
			days = tier.days
		}
	}
	return paise, days
}
func amountLabel(p int64) string { return fmt.Sprintf("₹%d.%02d", p/100, p%100) }

type paymentDraft struct {
	ref, nonce        string
	original, message int64
	review            mongo.PaymentReview
	days              int
	until             time.Time
}

// A new prompt replaces the admin's last one. A restart invalidates all previews.
var paymentDrafts sync.Map

func takePayment(admin, message int64, nonce string) (paymentDraft, bool) {
	v, ok := paymentDrafts.Load(admin)
	if !ok {
		return paymentDraft{}, false
	}
	d := v.(paymentDraft)
	if d.message != message || d.nonce != nonce || time.Now().After(d.until) || !paymentDrafts.CompareAndDelete(admin, d) {
		return paymentDraft{}, false
	}
	return d, true
}
func paymentNotice(bot *gotgbot.Bot, id int64, s string) error {
	_, err := bot.SendMessage(id, s, nil)
	return err
}
func promptPayment(bot *gotgbot.Bot, id int64, ref string, original int64) error {
	if ref == demoRef {
		return sendAmountPrompt(bot, id, ref, original, mongo.PaymentReview{}, demoPrompt+" for the sample receipt. Reply with 50 or type cancel.")
	}
	work, cancel := context.WithTimeout(_app.Ctx, 8*time.Second)
	defer cancel()
	review, err := _app.DB.PendingPayment(work, ref)
	if err != nil {
		return paymentNotice(bot, id, "Could not check payment. Reopen the receipt.")
	}
	if review.User == 0 {
		return paymentNotice(bot, id, "This request has already been handled.")
	}
	text := fmt.Sprintf("%s for user %d. Reply with an amount such as 50 or 30.50, or type cancel. Minimum ₹1.", paymentPrompt, review.User)
	return sendAmountPrompt(bot, id, ref, original, review, text)
}
func sendAmountPrompt(bot *gotgbot.Bot, id int64, ref string, original int64, review mongo.PaymentReview, text string) error {
	m, err := bot.SendMessage(id, text, &gotgbot.SendMessageOpts{ReplyMarkup: gotgbot.ForceReply{ForceReply: true}, ReplyParameters: &gotgbot.ReplyParameters{MessageId: original}})
	if err == nil {
		paymentDrafts.Store(draftSlot(id, ref == demoRef), paymentDraft{ref: ref, original: original, message: m.MessageId, review: review, until: time.Now().Add(15 * time.Minute)})
	}
	return err
}
func isPaymentReply(m *gotgbot.Message) bool {
	return m != nil && m.Chat.Type == "private" && m.From != nil && m.ReplyToMessage != nil && (strings.HasPrefix(m.ReplyToMessage.Text, paymentPrompt) || strings.HasPrefix(m.ReplyToMessage.Text, demoPrompt))
}

const stalePayment = "This preview is no longer active. Reopen the original receipt to check."

func paymentReply(bot *gotgbot.Bot, ctx *ext.Context) error {
	m := ctx.Message
	if !privateAdminOnly(bot, ctx) || m.Chat.Id != m.From.Id {
		return nil
	}
	id := m.From.Id
	d, ok := takePayment(draftSlot(id, strings.HasPrefix(m.ReplyToMessage.Text, demoPrompt)), m.ReplyToMessage.MessageId, "")
	if !ok {
		return paymentNotice(bot, id, stalePayment)
	}
	if strings.EqualFold(strings.TrimSpace(m.Text), "cancel") {
		return paymentNotice(bot, id, "Cancelled. No changes made.")
	}
	d.review.Paise, d.days = paymentAmount(m.Text)
	if d.days == 0 {
		return promptPayment(bot, id, d.ref, d.original)
	}
	return showPayment(bot, id, d)
}
func (d paymentDraft) preview(now time.Time) string {
	start := d.review.Previous
	label := "Extends from"
	if !start.After(now) {
		start = now
		label = "Estimated start"
	}
	expiryLabel := "Valid until"
	if !d.review.Previous.After(now) {
		expiryLabel = "Estimated expiry if confirmed now"
	}
	if _, suggested := paymentAmount(amountLabel(d.review.Paise)); suggested != d.days {
		label = fmt.Sprintf("⚠️ Manual override · suggested %d days\n%s", suggested, label)
	}
	return fmt.Sprintf("💳 Review payment\nUser %d\nVerified amount %s\nPremium · %d days\n%s %s\n%s %s\n\nConfirm only after checking the receipt.", d.review.User, amountLabel(d.review.Paise), d.days, label, premiumExpiryText(start), expiryLabel, premiumExpiryText(start.Add(time.Duration(d.days)*24*time.Hour)))
}
func showPayment(bot *gotgbot.Bot, id int64, d paymentDraft) error {
	d.nonce = primitive.NewObjectID().Hex()
	if d.ref == demoRef {
		d.nonce = "t" + d.nonce
	}
	button := func(label, action string) gotgbot.InlineKeyboardButton {
		return gotgbot.InlineKeyboardButton{Text: label, CallbackData: "premium|" + action + "|" + d.nonce}
	}
	rows := [][]gotgbot.InlineKeyboardButton{{button("✅ Confirm approval", "confirm")}}
	var choices []gotgbot.InlineKeyboardButton
	for _, tier := range supportTiers {
		label := strconv.Itoa(tier.days)
		if tier.days == d.days {
			label = "✓ " + label
		}
		choices = append(choices, button(label+" days", "select"+strconv.Itoa(tier.days)))
	}
	rows = append(rows, choices, []gotgbot.InlineKeyboardButton{button("Edit amount", "edit"), button("Cancel", "cancel")})
	text := d.preview(time.Now())
	if d.ref == demoRef {
		text = "🧪 TEST · No premium changes\n" + strings.Replace(text, "User 0", "Sample member", 1)
	}
	m, err := bot.SendMessage(id, text, &gotgbot.SendMessageOpts{ReplyParameters: &gotgbot.ReplyParameters{MessageId: d.original}, ReplyMarkup: gotgbot.InlineKeyboardMarkup{InlineKeyboard: rows}})
	if err == nil {
		d.message = m.MessageId
		paymentDrafts.Store(draftSlot(id, d.ref == demoRef), d)
	}
	return err
}
func paymentAction(bot *gotgbot.Bot, ctx *ext.Context, action, nonce string) error {
	cb := ctx.CallbackQuery
	id := cb.From.Id
	demo := len(nonce) == 25 && nonce[0] == 't'
	if !demo && len(nonce) != 24 {
		return nil
	}
	d, ok := takePayment(draftSlot(id, demo), cb.Message.GetMessageId(), nonce)
	if !ok {
		return paymentNotice(bot, id, stalePayment)
	}
	if action == "confirm" {
		return finishPayment(bot, ctx, d)
	}
	_, _, _ = cb.Message.EditReplyMarkup(bot, nil)
	switch action {
	case "cancel":
		return paymentNotice(bot, id, "Cancelled. No changes made.")
	case "edit":
		return promptPayment(bot, id, d.ref, d.original)
	}
	for _, tier := range supportTiers {
		if action == "select"+strconv.Itoa(tier.days) {
			d.days = tier.days
			return showPayment(bot, id, d)
		}
	}
	return nil
}
