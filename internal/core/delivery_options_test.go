package core

import (
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/Jisin0/autofilterbot/internal/app"
	"github.com/Jisin0/autofilterbot/internal/config"
	"github.com/Jisin0/autofilterbot/internal/model"
	"github.com/PaulSonOfLars/gotgbot/v2"
)

func TestTwoChannelDeliveries(t *testing.T) {
	old := _app
	_app = &Core{App: app.App{Config: &config.Config{}}}
	defer func() { _app = old }()
	sent := make(chan string, 4)
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if !strings.EqualFold(r.FormValue("parse_mode"), "HTML") || !strings.Contains(r.FormValue("reply_markup"), "close") {
			t.Error("missing HTML or keyboard")
		}
		sent <- r.FormValue("caption")
		fmt.Fprint(w, `{"ok":true,"result":{"message_id":1,"chat":{"id":11,"type":"private"},"date":1}}`)
	}))
	defer server.Close()
	bot, err := gotgbot.NewBot("123:test", &gotgbot.BotOpts{DisableTokenCheck: true, BotClient: &gotgbot.BaseBotClient{DefaultRequestOpts: &gotgbot.RequestOpts{APIURL: server.URL}}})
	if err != nil {
		t.Fatal(err)
	}
	for _, tc := range []struct {
		kind    string
		chat    int64
		minutes int
	}{{"document", 1, 5}, {"video", model.PremiumChannelID, 5}, {"document", model.PremiumChannelID, 0}, {"document", 1, 1}} {
		f := model.File{FileId: "media", ChatId: tc.chat, FileName: "A&B.mkv", FileType: tc.kind, FileSize: 10485760}
		opts := deliveryOptions(nil, &f, tc.minutes, inlineRows{{action("Delete", "close")}})
		if _, err := f.Send(bot, 11, opts); err != nil {
			t.Fatal(err)
		}
		got := <-sent
		if !strings.HasPrefix(got, "📦 <b>File Name — A&amp;B.mkv</b>\n\n📂 <b>File Size — 10.00 MB</b>") || strings.Contains(got, "(Malayalam subtitle ✅)") != (tc.chat == model.PremiumChannelID) {
			t.Fatal(got)
		}
		for _, handle := range []string{"Cine_budd_y", "cinebuddy2nd"} {
			if strings.Count(got, `<a href="https://t.me/`+handle+`">@`+handle+`</a>`) != 1 {
				t.Fatal(got)
			}
		}
		if tc.minutes == 0 && strings.Contains(got, "⚠") || tc.minutes > 0 && (strings.Index(got, "⚠") < strings.Index(got, "@cinebuddy2nd") || !strings.Contains(got, fmt.Sprintf("<b>%d minute", tc.minutes))) {
			t.Fatal(got)
		}
	}
}
