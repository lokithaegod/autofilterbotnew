package core

import (
	"fmt"
	"net/http"
	"net/http/httptest"
	"path"
	"strings"
	"sync/atomic"
	"testing"

	"github.com/Jisin0/autofilterbot/internal/app"
	"github.com/Jisin0/autofilterbot/internal/config"
	"github.com/Jisin0/autofilterbot/internal/model"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
	"go.uber.org/zap"
)

func TestTelegramDeliveryWithoutSubscriptionAndAdminGuards(t *testing.T) {
	var membership atomic.Int32
	const message = `{"ok":true,"result":{"message_id":1,"chat":{"id":100,"type":"private"},"date":1}}`
	replies := make(chan string, 8)
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch path.Base(r.URL.Path) {
		case "getChatMember":
			channel := r.FormValue("chat_id")
			if (channel != "-10001" && channel != "-10002") || r.FormValue("user_id") != "100" {
				t.Error("membership check used the wrong channel or user")
			}
			if channel == "-10002" && membership.Load() == 3 {
				fmt.Fprint(w, `{"ok":true,"result":{"status":"left","user":{"id":100,"first_name":"Tester"}}}`)
				return
			}
			switch membership.Load() {
			case 1, 3:
				fmt.Fprint(w, `{"ok":true,"result":{"status":"member","user":{"id":100,"first_name":"Tester"}}}`)
			case 2:
				fmt.Fprint(w, `{"ok":false,"error_code":400,"description":"Bad Request: chat not found"}`)
			default:
				fmt.Fprint(w, `{"ok":true,"result":{"status":"left","user":{"id":100,"first_name":"Tester"}}}`)
			}
		case "createChatInviteLink":
			fmt.Fprint(w, `{"ok":true,"result":{"invite_link":"https://t.me/+fixture","creates_join_request":false}}`)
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
	batch := (&BatchURLData{ChatId: -10003, StartMessageId: 42, EndMessageId: 42}).Encode()
	if err := sendStartPayload(bot, contextFor(100, "private", "/start "+batch), 100, batch); err != nil {
		t.Fatal(err)
	}
	expectReply("Fetching Media")
	expectReply("copied 42")
	callback := ext.NewContext(bot, &gotgbot.Update{CallbackQuery: &gotgbot.CallbackQuery{
		From:    gotgbot.User{Id: 100, FirstName: "Tester"},
		Data:    legacyDownloadPrefix + batch,
		Message: &gotgbot.Message{MessageId: 1, Chat: gotgbot.Chat{Id: 100, Type: "private"}},
	}}, nil)
	if err := resumeLegacyDownload(bot, callback); err != nil {
		t.Fatal(err)
	}
	expectReply("Fetching Media")
	expectReply("copied 42")

	_app.downloadSubscription = downloadSubscription{{channelID: -10001}}
	privateRequest := contextFor(100, "private", "/start "+batch)
	if err := sendStartPayload(bot, privateRequest, 100, batch); err != nil {
		t.Fatal(err)
	}
	expectReply(`"text":"Join Channel","url":"https://t.me/+fixture"`)
	if err := resumeLegacyDownload(bot, callback); err != nil {
		t.Fatal(err)
	}
	expectReply(`"text":"Try Again","callback_data":"checksub|` + batch)
	membership.Store(2)
	if err := sendStartPayload(bot, privateRequest, 100, batch); err != nil {
		t.Fatal(err)
	}
	expectReply("Telegram could not verify your membership")
	_app.downloadSubscription, err = parseAuthChannels("-10001, -10002")
	if err != nil {
		t.Fatal(err)
	}
	membership.Store(3)
	if err := sendStartPayload(bot, privateRequest, 100, batch); err != nil {
		t.Fatal(err)
	}
	expectReply(`"text":"Join Channel 2","url":"https://t.me/+fixture"`)

	membership.Store(1)
	if err := resumeLegacyDownload(bot, callback); err != nil {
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
