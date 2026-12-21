package config

import (
	"reflect"
	"testing"

	"github.com/Jisin0/autofilterbot/internal/button"
)

func TestWelcomeKeyboardPreservesSavedConfiguration(t *testing.T) {
	saved := [][]button.InlineKeyboardButton{
		{{Text: "Help", CallbackData: "cmd:help"}, {Text: "Search", IsInline: true}},
		{{Text: "Add me", Url: "https://t.me/test_bot?startgroup&admin=invite_users"}},
		{{Text: "Surprise Me", CallbackData: "surprise|all"}},
		{{Text: "Join channel", Url: "https://t.me/example"}},
		{{Text: "Old donation button", CallbackData: "cmd:donate"}},
	}
	c := &Config{StartButtons: saved, StartText: "Custom welcome"}
	first := c.GetStartMessage("test_bot")
	want := [][]button.InlineKeyboardButton{
		{{Text: "Help", CallbackData: "cmd:help"}},
		{{Text: "Join channel", Url: "https://t.me/example"}},
		{{Text: "⭐ Premium from ₹1", CallbackData: "cmd:donate"}},
	}
	if first.Text != "Custom welcome" || !reflect.DeepEqual(first.Keyboard, want) {
		t.Fatalf("unexpected welcome: %+v", first)
	}
	first.Keyboard[0][0].Text = "Changed output"
	if saved[0][0].Text != "Help" || len(saved[0]) != 2 || !reflect.DeepEqual(c.GetStartMessage("test_bot").Keyboard, want) {
		t.Fatal("welcome mutated saved configuration")
	}
	defaults := (&Config{}).GetStartMessage("test_bot").Keyboard
	for _, row := range defaults {
		for _, btn := range row {
			if btn.IsInline || btn.CallbackData == "surprise|all" || btn.Url != "" {
				t.Fatalf("legacy default action remains: %+v", btn)
			}
		}
	}
	if defaults[len(defaults)-1][0].CallbackData != "cmd:donate" {
		t.Fatal("default welcome is missing donation action")
	}
}

func TestLegacyWelcomeUsesFriendlyCaption(t *testing.T) {
	const old = "Welcome to CINE BUDDY! 🎬 Search our available files and enjoy!"
	const username = "AutofilterMGbot"
	for _, saved := range []string{old, " Welcome to CINE BUDDY! 🎬️\nSearch our available files and enjoy! "} {
		cfg := &Config{StartText: saved}
		got := cfg.GetStartMessage(username).Format(map[string]string{"welcome_name": "Sonat"})
		want := (&Config{}).GetStartMessage(username).Format(map[string]string{"welcome_name": "Sonat"})
		if got.Text != want.Text || !reflect.DeepEqual(got.Keyboard, want.Keyboard) || cfg.StartText != saved {
			t.Fatal("legacy welcome should render the personalized default without modifying settings")
		}
	}
	custom := old + " New announcements below."
	if got := (&Config{StartText: custom}).GetStartMessage(username).Text; got != custom {
		t.Fatal("custom welcome was replaced")
	}
}
