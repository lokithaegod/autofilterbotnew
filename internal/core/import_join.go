package core

import (
	"context"
	"regexp"
	"strings"
	"time"

	"github.com/PaulSonOfLars/gotgbot/v2"
)

var joinPrompt = regexp.MustCompile(`(?i)\b(?:join|subscribe)\b.{0,180}\b(?:channels?|groups?)\b`)
var joinCondition = regexp.MustCompile(`(?i)\b(?:must|required|need to|have to|please join|please subscribe|to (?:use|access|continue|search|get (?:the )?(?:files?|results?))|before (?:using|searching)|try again after)\b`)

func joinRequired(body string) bool {
	body = strings.Join(strings.Fields(body), " ")
	return joinPrompt.MatchString(body) && joinCondition.MatchString(body)
}

// Only the serial import worker sends these alerts.
type joinCooldown map[string]time.Time

var importJoins = joinCooldown{}

func (last joinCooldown) alert(provider string, owner int64, now time.Time, send func(int64, string, *gotgbot.SendMessageOpts) error) error {
	if owner <= 0 || (provider != tvProvider && provider != proSearchBot) || now.Before(last[provider]) {
		return nil
	}
	keys := gotgbot.InlineKeyboardMarkup{InlineKeyboard: [][]gotgbot.InlineKeyboardButton{
		{{Text: "Open @" + provider, Url: "https://t.me/" + provider}},
		{impButton("Import dashboard", "alertstatus")},
	}}
	msg := "⚠️ Channel join required\n\n@" + provider + " is blocking searches. Open the bot with your import account and review the required channel. After joining, repeat the search."
	if err := send(owner, msg, importMessageOptions(keys)); err != nil {
		return err
	}
	last[provider] = now.Add(time.Hour)
	return nil
}

func notifyImportJoin(ctx context.Context, provider string) {
	owner := importOwner.Load()
	if owner <= 0 {
		return
	}
	settings, err := _app.DB.ImportSettings(ctx)
	if err != nil || settings.Muted {
		return
	}
	err = importJoins.alert(provider, owner, time.Now(), func(id int64, text string, opts *gotgbot.SendMessageOpts) error {
		_, e := _app.Bot.SendMessage(id, text, opts)
		return e
	})
	if err != nil {
		_app.Log.Warn("private channel join alert delivery failed")
	}
}
