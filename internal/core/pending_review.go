package core

import (
	"context"
	"fmt"
	"strconv"
	"time"

	"github.com/Jisin0/autofilterbot/internal/database/mongo"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
)

func queueButton() gotgbot.InlineKeyboardButton {
	return gotgbot.InlineKeyboardButton{Text: "📋 View Pending Requests", CallbackData: "premium|queue|0"}
}
func receiptLabel(p mongo.PendingReceipt) string {
	name := fmt.Sprintf("ID %d", p.User)
	if p.Username != "" {
		name = "@" + p.Username + " · " + name
	}
	if !p.Created.IsZero() {
		name += "\nSubmitted " + p.Created.In(availabilityIST).Format("02 Jan 2006 · 3:04 PM IST")
	}
	return name
}
func pendingList(rows []mongo.PendingReceipt, page int64) gotgbot.InlineKeyboardMarkup {
	var keys gotgbot.InlineKeyboardMarkup
	for i, p := range rows[:min(len(rows), mongo.ReceiptPageSize)] {
		name := strconv.FormatInt(p.User, 10)
		if p.Username != "" {
			name = "@" + p.Username
		}
		icon := "📄"
		if p.File != "" {
			icon = "🧾"
		}
		label := fmt.Sprintf("%s %d · %s", icon, page*mongo.ReceiptPageSize+int64(i)+1, name)
		if !p.Created.IsZero() {
			label += p.Created.In(availabilityIST).Format(" · 02 Jan 15:04")
		}
		keys.InlineKeyboard = append(keys.InlineKeyboard, []gotgbot.InlineKeyboardButton{{Text: label, CallbackData: "premium|view|" + p.Token()}})
	}
	var nav []gotgbot.InlineKeyboardButton
	add := func(label string, n int64) {
		nav = append(nav, gotgbot.InlineKeyboardButton{Text: label, CallbackData: fmt.Sprintf("premium|queue|%d", n)})
	}
	if page > 0 {
		add("‹ Back", page-1)
	}
	add("↻ Refresh", page)
	if len(rows) > mongo.ReceiptPageSize {
		add("Next ›", page+1)
	}
	keys.InlineKeyboard = append(keys.InlineKeyboard, nav)
	return keys
}
func receiptKeys(p mongo.PendingReceipt) gotgbot.InlineKeyboardMarkup {
	return gotgbot.InlineKeyboardMarkup{InlineKeyboard: [][]gotgbot.InlineKeyboardButton{
		{{Text: "✅ Approve", CallbackData: "premium|amount|" + p.Token()}, {Text: "❌ Reject", CallbackData: "premium|reject|" + p.Token()}},
		{customerChatButton(p.User, p.Username)}, {queueButton()},
	}}
}

// Called only after premiumRequestCallback verifies a private admin chat.
func pendingAction(bot *gotgbot.Bot, ctx *ext.Context, action, ref string) error {
	id := ctx.CallbackQuery.From.Id
	work, cancel := context.WithTimeout(_app.Ctx, 6*time.Second)
	defer cancel()
	if action == "queue" {
		page, e := strconv.ParseUint(ref, 10, 24)
		if e != nil {
			return nil
		}
		rows, e := _app.DB.PendingReceipts(work, int64(page))
		if e != nil {
			return paymentNotice(bot, id, "Could not load requests. Please retry.")
		}
		if page > 0 && len(rows) == 0 {
			return pendingAction(bot, ctx, action, "0")
		}
		title := "📋 Pending premium requests · oldest first\nSelect a request to review. Times are in IST."
		if len(rows) == 0 {
			title = "✅ No pending premium requests."
		}
		_, e = bot.SendMessage(id, title, &gotgbot.SendMessageOpts{ReplyMarkup: pendingList(rows, int64(page))})
		return e
	}
	p, e := _app.DB.ReceiptByToken(work, ref)
	if e != nil {
		return paymentNotice(bot, id, "Could not load receipt. Please retry.")
	}
	if p.User <= 0 {
		return paymentNotice(bot, id, "This request is no longer pending. Refresh the list.")
	}
	if action == "reject" {
		keys := premiumButtons(gotgbot.InlineKeyboardButton{Text: "Confirm rejection", CallbackData: "premium|decline|" + ref}, gotgbot.InlineKeyboardButton{Text: "Cancel", CallbackData: "premium|keep|" + ref})
		_, e = bot.SendMessage(id, "Reject this premium request and notify the subscriber?\n"+receiptLabel(p), &gotgbot.SendMessageOpts{ReplyMarkup: keys})
		return e
	}
	return sendPendingReceipt(bot, id, p)
}
func sendPendingReceipt(bot *gotgbot.Bot, id int64, p mongo.PendingReceipt) error {
	var e error
	caption := "🧾 Pending premium request\n" + receiptLabel(p) + "\n\nVerify the payment before approving."
	keys := receiptKeys(p)
	if p.File != "" {
		if p.Document {
			_, e = bot.SendDocument(id, gotgbot.InputFileByID(p.File), &gotgbot.SendDocumentOpts{Caption: caption, ReplyMarkup: keys, ProtectContent: true})
		} else {
			_, e = bot.SendPhoto(id, gotgbot.InputFileByID(p.File), &gotgbot.SendPhotoOpts{Caption: caption, ReplyMarkup: keys, ProtectContent: true})
		}
		if e == nil {
			return nil
		}
	}
	_, e = bot.SendMessage(id, caption+"\nScreenshot unavailable. Check the original admin message or ask the subscriber for proof.", &gotgbot.SendMessageOpts{ReplyMarkup: keys})
	return e
}
