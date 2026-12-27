package core

import (
	"fmt"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"strconv"
	"strings"
)

type supportTier struct{ minAmount, days int }

var supportTiers = []supportTier{{0, 30}, {30, 60}, {50, 90}, {100, 200}}

func premiumOfferText() string {
	var b strings.Builder
	b.WriteString("💛 വലിയ തുക ബുദ്ധിമുട്ടാണോ? നിങ്ങൾക്ക് സൗകര്യമുള്ള തുക മതി. ₹1 നൽകിയാലും 30 ദിവസത്തെ Premium ലഭിക്കും.\n")
	for _, tier := range supportTiers[1:] {
		fmt.Fprintf(&b, "\n₹%d → %d ദിവസം", tier.minAmount, tier.days)
	}
	return b.String()
}

func offerButtons() []gotgbot.InlineKeyboardButton {
	var buttons []gotgbot.InlineKeyboardButton
	for _, tier := range supportTiers[1:] {
		buttons = append(buttons, gotgbot.InlineKeyboardButton{Text: fmt.Sprintf("₹%d · %d days", tier.minAmount, tier.days), Url: donationPageURL + "?method=razorpay&amount=" + strconv.Itoa(tier.minAmount)})
	}
	return buttons
}

// Only the reviewing admin selects a tier after verifying the actual payment.
func reviewButtons(ref string, user int64, username string) gotgbot.InlineKeyboardMarkup {
	var choices []gotgbot.InlineKeyboardButton
	for i, tier := range supportTiers {
		label := fmt.Sprintf("₹%d+ · %d days", tier.minAmount, tier.days)
		if i == 0 {
			label = "Below ₹30 · 30 days"
		}
		choices = append(choices, gotgbot.InlineKeyboardButton{Text: label, CallbackData: "premium|grant" + strconv.Itoa(tier.days) + "|" + ref})
	}
	return premiumButtons(append(choices, gotgbot.InlineKeyboardButton{Text: "Decline", CallbackData: "premium|decline|" + ref}, customerChatButton(user, username))...)
}
func grantDays(action string) (int, bool) {
	switch action {
	case "decline":
		return 0, true
	case "approve":
		return 30, true // pending legacy buttons explicitly offered 30 days
	}
	for _, tier := range supportTiers {
		if action == "grant"+strconv.Itoa(tier.days) {
			return tier.days, true
		}
	}
	return 0, false
}
