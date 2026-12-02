package core

import (
	"fmt"
	"net/http"
	"net/http/httptest"
	"path"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/Jisin0/autofilterbot/internal/app"
	"github.com/Jisin0/autofilterbot/internal/config"
	"github.com/Jisin0/autofilterbot/internal/fsub"
	"github.com/Jisin0/autofilterbot/internal/model"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
	"go.uber.org/zap"
)

func TestTelegramMembershipDeliveryAndAdminGuards(t *testing.T) {
	var joined atomic.Bool
	var staleLookup atomic.Bool
	const message = `{"ok":true,"result":{"message_id":1,"chat":{"id":100,"type":"private"},"date":1}}`
	replies := make(chan string, 8)
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch path.Base(r.URL.Path) {
		case "getChatMember":
			status := "left"
			if joined.Load() && !staleLookup.Swap(false) {
				status = "member"
			}
			fmt.Fprintf(w, `{"ok":true,"result":{"status":%q,"user":{"id":100,"first_name":"Tester","is_bot":false}}}`, status)
		case "sendMessage", "editMessageReplyMarkup":
			replies <- r.FormValue("text") + r.FormValue("reply_markup")
			fmt.Fprint(w, message)
		case "answerCallbackQuery", "deleteMessage":
			fmt.Fprint(w, `{"ok":true,"result":true}`)
		case "copyMessage":
			replies <- "copied " + r.FormValue("message_id")
			fmt.Fprint(w, message)
		case "sendDocument":
			replies <- r.FormValue("document")
			fmt.Fprint(w, message)
		default:
			t.Errorf("unexpected Telegram method %s", path.Base(r.URL.Path))
			w.WriteHeader(http.StatusNotFound)
		}
	}))
	defer server.Close()

	bot, err := gotgbot.NewBot("123:test", &gotgbot.BotOpts{
		DisableTokenCheck: true,
		BotClient: &gotgbot.BaseBotClient{
			DefaultRequestOpts: &gotgbot.RequestOpts{APIURL: server.URL},
		},
	})
	if err != nil {
		t.Fatal(err)
	}
	bot.Username = "fixture_bot"
	previous := _app
	_app = &Core{App: app.App{
		Log: zap.NewNop(), Bot: bot, Admins: []int64{200},
		Config: &config.Config{FsubChannels: []model.Channel{{ID: -10001, InviteLink: "https://t.me/fixture"}}},
	}}
	defer func() { _app = previous }()

	contextFor := func(user int64, chatType, text string) *ext.Context {
		return ext.NewContext(bot, &gotgbot.Update{Message: &gotgbot.Message{
			MessageId: 1,
			From:      &gotgbot.User{Id: user, FirstName: "Tester"},
			Chat:      gotgbot.Chat{Id: 100, Type: chatType},
			Text:      text,
		}}, nil)
	}
	expectReply := func(want string) {
		t.Helper()
		select {
		case response := <-replies:
			if !strings.Contains(response, want) {
				t.Errorf("Telegram reply %q does not contain %q", response, want)
			}
		default:
			t.Errorf("no Telegram reply containing %q", want)
		}
	}
	ctx := contextFor(100, "private", "/start fixture_token")
	if allowed, err := fsub.CheckFsub(_app, bot, ctx); allowed || err != nil {
		t.Fatalf("nonmember access = %v, error = %v", allowed, err)
	}
	expectReply("checksub|fixture_token")
	batch := (&BatchURLData{ChatId: -10003, StartMessageId: 42, EndMessageId: 42}).Encode()
	callback := ext.NewContext(bot, &gotgbot.Update{CallbackQuery: &gotgbot.CallbackQuery{
		From:    gotgbot.User{Id: 100, FirstName: "Tester"},
		Data:    fsub.CheckCallbackPrefix + batch,
		Message: &gotgbot.Message{MessageId: 1, Chat: gotgbot.Chat{Id: 100, Type: "private"}},
	}}, nil)
	if err := retryForceSubscribe(bot, callback); err != nil {
		t.Fatal(err)
	}
	expectReply("https://t.me/fixture")
	if err := CheckFsubAdmin(bot, contextFor(100, "private", "/checkfsub")); err != nil {
		t.Fatal(err)
	}
	expectReply("Join required for Channel 1")
	joined.Store(true)
	staleLookup.Store(true)
	if err := retryForceSubscribe(bot, callback); err != nil {
		t.Fatal(err)
	}
	expectReply("Fetching Media")
	expectReply("copied 42")
	if allowed, err := fsub.CheckFsub(_app, bot, ctx); !allowed || err != nil {
		t.Fatalf("member access = %v, error = %v", allowed, err)
	}

	joined.Store(false)
	request := &gotgbot.ChatJoinRequest{
		Chat: gotgbot.Chat{Id: -10001},
		From: gotgbot.User{Id: 100, FirstName: "Tester"},
		Date: time.Now().Unix(),
	}
	requestCtx := ext.NewContext(bot, &gotgbot.Update{ChatJoinRequest: request}, nil)
	if err := HandleJoinRequest(bot, requestCtx); err != nil {
		t.Fatal(err)
	}
	if allowed, err := fsub.CheckFsub(_app, bot, ctx); allowed || err != nil {
		t.Fatalf("direct join channel allowed a request: %v, %v", allowed, err)
	}
	expectReply("https://t.me/fixture")
	_app.Config.FsubChannels[0].CreatesJoinRequest = true
	if err := HandleJoinRequest(bot, requestCtx); err != nil {
		t.Fatal(err)
	}
	if err := retryForceSubscribe(bot, callback); err != nil {
		t.Fatal(err)
	}
	expectReply("Fetching Media")
	expectReply("copied 42")

	indexed := model.File{FileType: model.FileTypeDocument, FileId: "fixture-document-id"}
	if _, err := indexed.Send(bot, 100, &model.SendFileOpts{Caption: "Subtitle ZIP"}); err != nil {
		t.Fatal(err)
	}
	expectReply(indexed.FileId)

	if err := CmdIndex(bot, contextFor(100, "private", "/index")); err != nil {
		t.Fatal(err)
	}
	expectReply("𝖮𝗇𝗅𝗒")
	if err := HealthCommand(bot, contextFor(200, "supergroup", "/health")); err != nil {
		t.Fatal(err)
	}
	expectReply("private chat")
}
