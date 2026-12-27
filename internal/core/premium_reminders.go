package core

import (
	"context"
	"errors"
	"fmt"
	"time"

	"github.com/PaulSonOfLars/gotgbot/v2"
)

// Keep the morning and evening windows separate. A sleeping instance can
// catch up in the same window without sending both notices together.
func premiumReminderSlot(now time.Time) time.Time {
	day := requestDay(now)
	switch hour := now.In(availabilityIST).Hour(); {
	case hour >= 9 && hour < 12:
		return day.Add(9 * time.Hour)
	case hour >= 18 && hour < 21:
		return day.Add(18 * time.Hour)
	default:
		return time.Time{}
	}
}

func premiumReminderText(slot, expiry time.Time) string {
	days := int(requestDay(expiry).Sub(requestDay(slot)) / (24 * time.Hour))
	when := fmt.Sprintf("%d ദിവസം കഴിഞ്ഞ്", days)
	if days == 1 {
		when = "നാളെ"
	}
	return "🍿 കഥ തുടരട്ടെ!\n\nനിങ്ങളുടെ പ്രീമിയം " + when + " അവസാനിക്കും.\n📅 " + premiumExpiryText(expiry) + "\n\nഇപ്പോൾ പുതുക്കിയാലും ബാക്കിയുള്ള ദിവസങ്ങൾ നഷ്ടമാകില്ല.\n\n" + premiumOffers
}

func runPremiumReminders(ctx context.Context, bot *gotgbot.Bot) {
	for ctx.Err() == nil {
		delay := time.Minute
		slot := premiumReminderSlot(time.Now())
		if !slot.IsZero() {
			work, cancel := context.WithTimeout(ctx, 50*time.Second)
			retry, err := sendPremiumReminders(work, bot, slot, time.Now)
			cancel()
			if err != nil && ctx.Err() == nil {
				_app.Log.Warn("premium reminder run interrupted")
			}
			delay = max(delay, retry)
		}
		select {
		case <-ctx.Done():
			return
		case <-time.After(delay):
		}
	}
}

func sendPremiumReminders(ctx context.Context, bot *gotgbot.Bot, slot time.Time, clock func() time.Time) (time.Duration, error) {
	from := requestDay(slot).AddDate(0, 0, 1)
	to := from.AddDate(0, 0, 3)
	for ctx.Err() == nil && premiumReminderSlot(clock()).Equal(slot) {
		item, err := _app.DB.ClaimPremiumReminder(ctx, from, to, slot)
		if err != nil || item.User == 0 {
			return 0, err
		}
		blocked, err := _app.DB.IsUserBlocked(item.User)
		if err == nil && blocked {
			continue
		}
		if err == nil {
			var expiry time.Time
			expiry, err = _app.DB.PremiumExpiry(ctx, item.User)
			if err == nil && !expiry.Equal(item.Expiry) {
				continue
			}
		}
		retry := time.Duration(0)
		if err == nil {
			_, err = bot.SendMessage(item.User, premiumReminderText(slot, item.Expiry), &gotgbot.SendMessageOpts{ReplyMarkup: premiumButtons(renewButton(), donationSupportButton())})
			var te *gotgbot.TelegramError
			if errors.As(err, &te) {
				if te.Code == 403 || te.Code == 400 {
					continue
				}
				if te.ResponseParams != nil {
					retry = time.Duration(te.ResponseParams.RetryAfter) * time.Second
				}
			}
		}
		if err != nil {
			finish, cancel := context.WithTimeout(_app.Ctx, 5*time.Second)
			defer cancel()
			return retry, errors.Join(err, _app.DB.ReleasePremiumReminder(finish, item, slot))
		}
		select {
		case <-ctx.Done():
			return 0, ctx.Err()
		case <-time.After(150 * time.Millisecond):
		}
	}
	return 0, nil
}
