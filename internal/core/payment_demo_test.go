package core

import (
	"fmt"
	"github.com/Jisin0/autofilterbot/internal/app"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
	"net/http"
	"net/http/httptest"
	"path"
	"strings"
	"testing"
)

func TestPaymentDemo(t *testing.T) {
	const id int64 = 4321
	out := make(chan string, 20)
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch path.Base(r.URL.Path) {
		case "sendMessage", "editMessageReplyMarkup":
			if r.FormValue("chat_id") != "4321" {
				t.Error("unexpected recipient")
			}
			if r.FormValue("text") != "" {
				out <- r.FormValue("text") + r.FormValue("reply_markup")
			}
			fmt.Fprint(w, `{"ok":true,"result":{"message_id":12,"chat":{"id":4321,"type":"private"},"date":1}}`)
		case "answerCallbackQuery":
			fmt.Fprint(w, `{"ok":true,"result":true}`)
		default:
			t.Error("unexpected API call")
			w.WriteHeader(400)
		}
	}))
	defer server.Close()
	bot, err := gotgbot.NewBot("123:test", &gotgbot.BotOpts{DisableTokenCheck: true, BotClient: &gotgbot.BaseBotClient{DefaultRequestOpts: &gotgbot.RequestOpts{APIURL: server.URL}}})
	if err != nil {
		t.Fatal(err)
	}
	old := _app
	_app = &Core{App: app.App{Bot: bot, Admins: []int64{id}}} // nil DB: any real receipt access fails
	defer func() { _app = old; paymentDrafts.Delete(id); paymentDrafts.Delete(-id) }()
	paymentDrafts.Store(id, paymentDraft{ref: "live"})
	user := gotgbot.User{Id: id}
	msg := &gotgbot.Message{MessageId: 12, From: &user, Chat: gotgbot.Chat{Id: id, Type: "private"}, Text: "/start testpayment"}
	ctx := ext.NewContext(bot, &gotgbot.Update{Message: msg}, nil)
	check := func(err error, want string) {
		t.Helper()
		if err != nil {
			t.Fatal(err)
		}
		select {
		case got := <-out:
			if !strings.Contains(got, want) {
				t.Fatal(got, want)
			}
		default:
			t.Fatal("missing", want)
		}
	}
	user.Id = 123
	msg.Chat.Id = 123
	if err := StartCommand(bot, ctx); err != nil || len(out) != 0 {
		t.Fatal("non-admin")
	}
	user.Id = id
	msg.Chat.Id = id
	check(StartCommand(bot, ctx), "Sample")
	tap := func(action, ref string) error {
		return premiumRequestCallback(bot, ext.NewContext(bot, &gotgbot.Update{CallbackQuery: &gotgbot.CallbackQuery{Message: msg, From: user, Data: "premium|" + action + "|" + ref}}, nil))
	}
	check(tap("amount", demoRef), demoPrompt)
	msg.ReplyToMessage = &gotgbot.Message{MessageId: 12, Text: demoPrompt}
	msg.Text = "50"
	if !isPaymentReply(msg) {
		t.Fatal("reply ignored")
	}
	check(paymentReply(bot, ctx), "90 days")
	nonce := func() string { v, _ := paymentDrafts.Load(-id); return v.(paymentDraft).nonce }
	check(tap("select200", nonce()), "200 days")
	check(tap("edit", nonce()), demoPrompt)
	msg.Text = "30"
	check(paymentReply(bot, ctx), "60 days")
	token := nonce()
	check(tap("confirm", token), "Approval simulated")
	check(tap("confirm", token), stalePayment)
	check(tap("decline", demoRef), "Declined")
	if v, _ := paymentDrafts.Load(id); v.(paymentDraft).ref != "live" {
		t.Fatal("replaced real draft")
	}
}
