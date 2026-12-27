package core

import (
	"context"
	"errors"
	"fmt"
	"time"

	"github.com/PaulSonOfLars/gotgbot/v2"
	"go.uber.org/zap"
)

// Each appointment has a short catch-up window for restarts. Never replay
// missed appointments in bulk or send after the membership has expired.
func renewalSlot(now time.Time) (time.Time, bool) {
	t := now.In(availabilityIST)
	slot := time.Date(t.Year(), t.Month(), t.Day(), t.Hour(), 0, 0, 0, availabilityIST)
	return slot, (t.Hour() == 9 || t.Hour() == 18) && t.Minute() < 30
}

func renewalText(expiry, now time.Time) string {
	remaining := expiry.Sub(now)
	lead := "🎬 സിനിമ തീർന്നാലും കൂട്ടുകെട്ട് തുടരട്ടെ!"
	if remaining < 24*time.Hour {
		lead = "⏳ CineBuddy Premium അവസാനിക്കാൻ ഇനി ഒരു ദിവസത്തിൽ താഴെ!"
	}
	return fmt.Sprintf("%s\n\nനിങ്ങളുടെ Premium കാലാവധി %s വരെ.\n\n%s\n\nനേരത്തേ പുതുക്കിയാലും ബാക്കിയുള്ള ദിവസങ്ങൾ നഷ്ടമാകില്ല. പണമടച്ച ശേഷം സ്ക്രീൻഷോട്ട് അയയ്ക്കൂ.", lead, premiumExpiryText(expiry), premiumOfferText())
}

func runRenewals(ctx context.Context, bot *gotgbot.Bot) {
	setup, cancel := context.WithTimeout(ctx, 15*time.Second)
	if err := _app.DB.EnsureRenewalIndex(setup); err != nil {
		_app.Log.Warn("renewal index unavailable", zap.Error(err))
	}
	cancel()
	var finished time.Time
	delay := time.Duration(0)
	for {
		select {
		case <-ctx.Done():
			return
		case <-time.After(delay):
		}
		delay = 15 * time.Second
		now := time.Now()
		slot, ok := renewalSlot(now)
		if !ok || slot.Equal(finished) {
			continue
		}
		work, stop := context.WithTimeout(ctx, 8*time.Second)
		member, err := _app.DB.ClaimRenewal(work, slot, now)
		stop()
		if err != nil {
			_app.Log.Warn("renewal lookup failed", zap.Error(err))
			continue
		}
		if member.UserID == 0 {
			finished = slot
			continue
		}
		delay = 150 * time.Millisecond
		blocked, err := _app.DB.IsUserBlocked(member.UserID)
		if err != nil || blocked {
			continue
		}
		work, stop = context.WithTimeout(ctx, 8*time.Second)
		expiry, err := _app.DB.PremiumExpiry(work, member.UserID)
		stop()
		if err != nil || !expiry.Equal(member.Expiry) || !expiry.After(time.Now()) {
			continue
		}
		work, stop = context.WithTimeout(ctx, 15*time.Second)
		_, err = bot.SendMessageWithContext(work, member.UserID, renewalText(expiry, time.Now()), &gotgbot.SendMessageOpts{ReplyMarkup: premiumButtons(renewButton(), donationSupportButton())})
		stop()
		if err == nil {
			continue
		}
		var tg *gotgbot.TelegramError
		if errors.As(err, &tg) && tg.Code == 429 {
			delay = time.Minute
			if tg.ResponseParams != nil {
				delay = max(delay, time.Duration(tg.ResponseParams.RetryAfter)*time.Second)
			}
			work, stop = context.WithTimeout(ctx, 5*time.Second)
			if e := _app.DB.ReleaseRenewal(work, member, slot); e != nil {
				_app.Log.Warn("renewal retry unavailable")
			}
			stop()
		} else {
			_app.Log.Warn("renewal delivery failed")
		}
	}
}

func renewButton() gotgbot.InlineKeyboardButton {
	return gotgbot.InlineKeyboardButton{Text: "⭐ Renew Premium", CallbackData: "cmd:donate"}
}
