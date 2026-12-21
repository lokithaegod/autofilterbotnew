package core

import (
	"strings"
	"testing"

	"github.com/Jisin0/autofilterbot/internal/config"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
)

func TestCineBuddyWelcomeCaption(t *testing.T) {
	app := &Core{}
	app.Bot = &gotgbot.Bot{}
	cfg := &config.Config{}
	for name, want := range map[string]string{"": "there", "A&B <3": "A&amp;B &lt;3"} {
		ctx := &ext.Context{EffectiveChat: &gotgbot.Chat{Type: "private"}, EffectiveUser: &gotgbot.User{FirstName: name}}
		msg := cfg.GetStartMessage("AutofilterMGbot").Format(app.BasicMessageValues(ctx))
		if !strings.Contains(msg.Text, "Hey "+want+"! I'm your CineBuddy.") ||
			!strings.Contains(msg.Text, "Interstellar 2014") || !strings.Contains(msg.Text, "₹1") ||
			len([]rune(msg.Text)) > 1024 {
			t.Fatalf("unexpected caption: %s", msg.Text)
		}
	}
}
