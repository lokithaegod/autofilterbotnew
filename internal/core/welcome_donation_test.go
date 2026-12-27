package core

import (
	"context"
	"fmt"
	"net/http"
	"net/http/httptest"
	"path"
	"strings"
	"testing"

	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
)

func TestWelcomeDonationCallback(t *testing.T) {
	for _, fallback := range []bool{false, true} {
		t.Run(fmt.Sprintf("photoFallback=%v", fallback), func(t *testing.T) {
			answered, delivered := false, false
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				method := path.Base(r.URL.Path)
				switch method {
				case "answerCallbackQuery":
					answered = true
					fmt.Fprint(w, `{"ok":true,"result":true}`)
					return
				case "sendPhoto", "sendMessage":
					if !answered {
						t.Error("callback not acknowledged before delivery")
					}
					if r.FormValue("chat_id") != "100" {
						t.Error("donation was not sent to the clicking user")
					}
					if method == "sendPhoto" && fallback {
						fmt.Fprint(w, `{"ok":false,"error_code":400,"description":"photo unavailable"}`)
						return
					}
					text := r.FormValue("caption") + r.FormValue("text")
					buttons := r.FormValue("reply_markup")
					if !strings.Contains(text, "30 ദിവസത്തെ") || !strings.Contains(text, "₹100") || !strings.Contains(buttons, "amount=30") || !strings.Contains(buttons, donationSupportURL) || !strings.Contains(buttons, donationRazorpayURL) || !strings.Contains(buttons, "premium|receipt") {
						t.Error("existing donation details or payment actions missing")
					}
					delivered = true
					fmt.Fprint(w, `{"ok":true,"result":{"message_id":1,"date":1,"chat":{"id":100,"type":"private"}}}`)
				default:
					t.Errorf("unexpected method %s", method)
					w.WriteHeader(404)
				}
			}))
			defer server.Close()
			bot, err := gotgbot.NewBot("123:test", &gotgbot.BotOpts{DisableTokenCheck: true, BotClient: &gotgbot.BaseBotClient{DefaultRequestOpts: &gotgbot.RequestOpts{APIURL: server.URL}}})
			if err != nil {
				t.Fatal(err)
			}
			previous := _app
			_app = &Core{Ctx: context.Background()}
			defer func() { _app = previous }()
			ctx := ext.NewContext(bot, &gotgbot.Update{CallbackQuery: &gotgbot.CallbackQuery{
				Id: "welcome", Data: "cmd:donate", From: gotgbot.User{Id: 100},
				Message: gotgbot.Message{MessageId: 1, Chat: gotgbot.Chat{Id: 100, Type: "private"}},
			}}, nil)
			if err := StaticCommands(bot, ctx); err != nil {
				t.Fatal(err)
			}
			if !answered || !delivered {
				t.Fatal("welcome button did not complete donation flow")
			}
		})
	}
}
