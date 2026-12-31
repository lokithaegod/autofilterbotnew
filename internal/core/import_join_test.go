package core

import (
	"errors"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"strings"
	"testing"
	"time"
)

func TestImportJoinPrompt(t *testing.T) {
	for s, want := range map[string]bool{
		"❗ Join \"SearchBot users Channel\" to use this Bot!👇👇": true,
		"You must subscribe to our\nchannels first":             true,
		"Join our channel for latest releases":                  false,
		"Search results for Join the Party":                     false,
		"No results. Please try again":                          false,
	} {
		if joinRequired(s) != want {
			t.Errorf("prompt %q", s)
		}
	}
}
func TestImportJoinDM(t *testing.T) {
	last := joinCooldown{}
	now := time.Now()
	calls := 0
	send := func(id int64, body string, o *gotgbot.SendMessageOpts) error {
		calls++
		kb := o.ReplyMarkup.(gotgbot.InlineKeyboardMarkup).InlineKeyboard
		if id != 123 || !strings.Contains(body, "Channel join required") || kb[0][0].Url != "https://t.me/"+tvProvider {
			t.Fatal("unexpected DM")
		}
		if calls == 1 {
			return errors.New("delivery failed")
		}
		return nil
	}
	last.alert(tvProvider, 0, now, send)
	last.alert("other", 123, now, send)
	if calls != 0 {
		t.Fatal("invalid target")
	}
	if last.alert(tvProvider, 123, now, send) == nil {
		t.Fatal("delivery failure lost")
	}
	last.alert(tvProvider, 123, now, send)
	last.alert(tvProvider, 123, now.Add(time.Minute), send)
	if calls != 2 || !last[proSearchBot].IsZero() {
		t.Fatal("cooldown")
	}
	last.alert(tvProvider, 123, now.Add(time.Hour), send)
	if calls != 3 {
		t.Fatal("alert did not resume")
	}
}
