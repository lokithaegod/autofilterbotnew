package core

import (
	"crypto/sha256"
	"fmt"
	"net/http"
	"net/http/httptest"
	"path"
	"strings"
	"testing"

	"github.com/PaulSonOfLars/gotgbot/v2"
)

func TestCineBuddyWelcome(t *testing.T) {
	if fmt.Sprintf("%x", sha256.Sum256(welcomeVideo)) != "bc59881ed60e8c73d0885d3956a8e1c51b2e5624c8d9df34cbd92c15c6d13f2a" {
		t.Fatal("unexpected welcome animation")
	}
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if path.Base(r.URL.Path) != "sendAnimation" || r.FormValue("caption") != "Hello" ||
			!strings.Contains(r.FormValue("reply_markup"), "cmd:donate") {
			t.Error("unexpected welcome request")
		}
		if r.FormValue("chat_id") == "100" {
			if r.MultipartForm == nil || len(r.MultipartForm.File) == 0 {
				t.Error("missing animation upload")
			}
		} else if r.FormValue("animation") != "cached" {
			t.Error("expected cached animation")
		}
		fmt.Fprint(w, `{"ok":true,"result":{"message_id":1,"chat":{"id":100,"type":"private"},"animation":{"file_id":"cached","file_unique_id":"unique","width":1280,"height":720,"duration":7}}}`)
	}))
	defer server.Close()
	bot, err := gotgbot.NewBot("123:test", &gotgbot.BotOpts{DisableTokenCheck: true, BotClient: &gotgbot.BaseBotClient{DefaultRequestOpts: &gotgbot.RequestOpts{APIURL: server.URL}}})
	if err != nil {
		t.Fatal(err)
	}
	defer welcomeIDs.Delete(bot.Id)
	keyboard := gotgbot.InlineKeyboardMarkup{InlineKeyboard: [][]gotgbot.InlineKeyboardButton{{{Text: "Premium", CallbackData: "cmd:donate"}}}}
	for _, chatID := range []int64{100, 101} {
		if err := sendWelcomeAnimation(bot, chatID, "Hello", keyboard); err != nil {
			t.Fatal(err)
		}
	}
}
