package core

import (
	"context"
	"fmt"
	"strconv"
	"strings"
	"time"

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
	work, cancel := context.WithTimeout(_app.Ctx, 8*time.Second)
	defer cancel()
	args := ctx.Args()
	command, _, _ := strings.Cut(strings.ToLower(args[0]), "@")
	now := time.Now()
	switch command {
	case "/premiumcode":
		if !privateAdminOnly(bot, ctx) {
			return nil
		}
		if len(args) != 2 {
			return reply("Usage: /premiumcode <subscriber Telegram user ID>")
		}
		userID, err := strconv.ParseInt(args[1], 10, 64)
		if err != nil || userID <= 0 {
			return reply("Enter the subscriber’s numeric Telegram user ID.")
		}
		code, err := _app.DB.IssuePremiumCode(work, userID)
		if err != nil {
			return err
		}
		return reply(fmt.Sprintf("One-time code for Telegram user %d. Send this privately to that subscriber.\n\n/redeem %s", userID, code))
	case "/redeem":
		if len(args) != 2 || len(args[1]) != 32 {
			return reply("Usage: /redeem <premium code>")
		}
		expiry, err := _app.DB.RedeemPremiumCode(work, msg.From.Id, strings.ToLower(args[1]), now)
		if err != nil {
			return err
		}
		if expiry.IsZero() {
			return reply("This code is invalid, has been used, or belongs to a different Telegram account.")
		}
		return reply("Premium active until " + premiumExpiryText(expiry) + ".")
	default:
		expiry, err := _app.DB.PremiumExpiry(work, msg.From.Id)
		if err != nil {
			return err
		}
		if !expiry.After(now) {
			return reply("You do not have an active premium membership.")
		}
		return reply("Premium active until " + premiumExpiryText(expiry) + ".")
	}
}

func premiumExpiryText(expiry time.Time) string {
	return expiry.In(time.FixedZone("IST", (5*60+30)*60)).Format("02 Jan 2006 at 15:04 MST")
}
