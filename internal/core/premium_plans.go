package core

import (
	"fmt"

	"github.com/PaulSonOfLars/gotgbot/v2"
)

type premiumPlan struct {
	action string
	amount int
	months int
	label  string
}

var premiumPlans = []premiumPlan{
	{"plan30", 30, 3, "₹30 · 3 months"},
	{"plan50", 50, 6, "₹50 · 6 months"},
	{"plan100", 100, 12, "₹100 · 1 year"},
}

const premiumPitch = "🎬 അടുത്ത എപ്പിസോഡിലും കൂടെയുണ്ടാകാം!\n\n" + premiumOffers
const premiumOffers = "⭐ Premium Malayalam Muxed Files\n₹30 · 3 months   |   ₹50 · 6 months   |   ₹100 · 1 year\n\n❤️ തുക ഒരു തടസ്സമാകേണ്ട. നിങ്ങൾക്ക് കഴിയുന്നത്ര മതി!\nചെറിയ സംഭാവനയ്ക്കും 30 ദിവസത്തെ പ്രീമിയം."

func planForAction(action string) (premiumPlan, bool) {
	if action == "approve" {
		return premiumPlan{action: "approve", label: "30 days"}, true
	}
	for _, p := range premiumPlans {
		if p.action == action {
			return p, true
		}
	}
	return premiumPlan{}, false
}

func premiumReviewButtons(ref string, user int64, username string) gotgbot.InlineKeyboardMarkup {
	buttons := []inlineButton{}
	for _, p := range premiumPlans {
		buttons = append(buttons, action("Approve "+p.label, "premium|"+p.action+"|"+ref))
	}
	return premiumButtons(append(buttons, action("Approve other amount · 30 days", "premium|approve|"+ref), action("Decline", "premium|decline|"+ref), customerChatButton(user, username))...)
}

func donationPlanRows() inlineRows {
	var rows inlineRows
	for _, p := range premiumPlans {
		rows = append(rows, []inlineButton{{Text: "⭐ " + p.label, Url: fmt.Sprintf("%s?method=razorpay&amount=%d", donationPageURL, p.amount)}})
	}
	return rows
}

func renewButton() inlineButton { return action("❤️ Donate / Renew Premium", "cmd:donate") }
