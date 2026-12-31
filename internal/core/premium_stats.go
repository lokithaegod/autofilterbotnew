package core

import (
	"context"
	"fmt"
	"time"

	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
)

func PremiumStats(bot *gotgbot.Bot, ctx *ext.Context) error {
	if !privateAdminOnly(bot, ctx) {
		return nil
	}
	work, cancel := context.WithTimeout(_app.Ctx, 8*time.Second)
	defer cancel()
	stats, err := _app.DB.PremiumStatistics(work, time.Now())
	if err != nil {
		return err
	}
	_, err = ctx.Message.Reply(bot, fmt.Sprintf(
		"Premium statistics\n\nActive premium users: %d\nExpiring within 7 days: %d\nApproved donation receipts: %d\nPending requests: %d",
		stats.Active, stats.Expiring, stats.Approved, stats.Pending), &gotgbot.SendMessageOpts{ReplyMarkup: premiumButtons(queueButton())})
	return err
}
