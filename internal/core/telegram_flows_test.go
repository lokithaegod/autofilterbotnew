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
	var joined atomic.Int32
	var wrongAccount atomic.Bool
	const message = `{"ok":true,"result":{"message_id":1,"chat":{"id":100,"type":"private"},"date":1}}`
	replies := make(chan string, 8)
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch path.Base(r.URL.Path) {
		case "getChatMember":
			status := "left"
			if joined.Load() == 2 || (joined.Load() == 1 && r.FormValue("chat_id") == "-10001") {
				status = "member"
			}
			userID := 100
			if wrongAccount.Load() && r.FormValue("chat_id") == "-10002" {
				userID = 101
			}
			fmt.Fprintf(w, `{"ok":true,"result":{"status":%q,"user":{"id":%d,"first_name":"Tester","is_bot":false}}}`, status, userID)
		case "sendMessage", "editMessageText":
			replies <- r.FormValue("text") + r.FormValue("reply_markup")
			fmt.Fprint(w, message)
		case "approveChatJoinRequest":
			replies <- "approved " + r.FormValue("chat_id")
			fmt.Fprint(w, `{"ok":true,"result":true}`)
		case "copyMessage":
			replies <- "delivered batch file " + r.FormValue("message_id")
			fmt.Fprint(w, message)
		case "deleteMessage", "answerCallbackQuery":
			fmt.Fprint(w, `{"ok":true,"result":true}`)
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
		Config: &config.Config{FsubChannels: []model.Channel{
			{ID: -10001, Title: "First channel", InviteLink: "https://t.me/fixture"},
			{ID: -10002, Title: "Second channel", InviteLink: "https://t.me/fixture2", CreatesJoinRequest: true},
		}},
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
	expectReply(`"text":"Get Files","callback_data":"fsubretry|fixture_token"`)
	joined.Store(1)
	retryCtx := ext.NewContext(bot, &gotgbot.Update{CallbackQuery: &gotgbot.CallbackQuery{
		From:    gotgbot.User{Id: 100, FirstName: "Tester"},
		Data:    "fsubretry|fixture_token",
		Message: &gotgbot.Message{MessageId: 1, Chat: gotgbot.Chat{Id: 100, Type: "private"}},
	}}, nil)
	if allowed, err := fsub.CheckFsub(_app, bot, retryCtx); allowed || err != nil {
		t.Fatalf("one joined channel must remain blocked: %v, %v", allowed, err)
	}
	select {
	case response := <-replies:
		if strings.Contains(response, "Join First channel") || !strings.Contains(response, "Request to join Second channel") || !strings.Contains(response, "approve it automatically") {
			t.Fatalf("unexpected remaining membership prompt: %s", response)
		}
	default:
		t.Fatal("expected a membership prompt")
	}
	joined.Store(2)
	if allowed, err := fsub.CheckFsub(_app, bot, retryCtx); !allowed || err != nil {
		t.Fatalf("member access = %v, error = %v", allowed, err)
	}

	// Telegram can report a leave before its membership lookup reflects it.
	update := &gotgbot.Update{UpdateId: 99, ChatMember: &gotgbot.ChatMemberUpdated{
		Date:          time.Now().Unix(),
		Chat:          gotgbot.Chat{Id: -10002},
		NewChatMember: gotgbot.ChatMemberLeft{User: gotgbot.User{Id: 100}},
	}}
	if err := HandleForceSubMembershipUpdate(bot, ext.NewContext(bot, update, nil)); err != nil {
		t.Fatal(err)
	}
	if allowed, err := fsub.CheckFsub(_app, bot, retryCtx); allowed || err != nil {
		t.Fatalf("access after leaving = %v, error = %v", allowed, err)
	}
	expectReply("Second channel")

	rejoin := *update.ChatMember
	rejoin.NewChatMember = gotgbot.ChatMemberMember{User: gotgbot.User{Id: 100}}
	if err := HandleForceSubMembershipUpdate(bot, ext.NewContext(bot, &gotgbot.Update{
		UpdateId: 100, ChatMember: &rejoin,
	}, nil)); err != nil {
		t.Fatal(err)
	}
	if allowed, err := fsub.CheckFsub(_app, bot, retryCtx); !allowed || err != nil {
		t.Fatalf("access after rejoining = %v, error = %v", allowed, err)
	}

	// Reuse the same download link after leaving. A successful delivery
	// must never grant permission for a later request.
	batch := (&BatchURLData{ChatId: -10005, StartMessageId: 42, EndMessageId: 42}).Encode()
	batchCtx := contextFor(100, "private", "/start "+batch)
	batchRetry := ext.NewContext(bot, &gotgbot.Update{CallbackQuery: &gotgbot.CallbackQuery{
		From:    gotgbot.User{Id: 100, FirstName: "Tester"},
		Data:    fsub.RetryCallbackData(batchCtx.Args()),
		Message: &gotgbot.Message{MessageId: 1, Chat: gotgbot.Chat{Id: 100, Type: "private"}},
	}}, nil)
	if err := ForceSubscribeRetry(bot, batchRetry); err != nil {
		t.Fatal(err)
	}
	expectReply("Fetching Media")
	expectReply("delivered batch file 42")

	joined.Store(1)
	if err := sendStartPayload(bot, batchCtx, 100, batch); err != nil {
		t.Fatal(err)
	}
	expectReply("Second channel")
	select {
	case response := <-replies:
		t.Fatalf("unexpected response after losing membership: %s", response)
	default:
	}

	joinRequest := func(channelID int64) error {
		return HandleJoinRequest(bot, ext.NewContext(bot, &gotgbot.Update{ChatJoinRequest: &gotgbot.ChatJoinRequest{
			Chat: gotgbot.Chat{Id: channelID},
			From: gotgbot.User{Id: 100, FirstName: "Tester"},
		}}, nil))
	}
	if err := joinRequest(-10003); err != nil {
		t.Fatal(err)
	}
	if err := joinRequest(-10002); err != nil {
		t.Fatal(err)
	}
	expectReply("approved -10002")
	select {
	case response := <-replies:
		t.Fatalf("unexpected delivery before both memberships were verified: %s", response)
	default:
	}

	joined.Store(2)
	if err := HandleForceSubMembershipUpdate(bot, ext.NewContext(bot, &gotgbot.Update{
		UpdateId: 101, ChatMember: &rejoin,
	}, nil)); err != nil {
		t.Fatal(err)
	}
	expectReply("Fetching Media")
	expectReply("delivered batch file 42")
	joined.Store(1)

	joined.Store(2)
	wrongAccount.Store(true)
	if allowed, err := fsub.CheckFsub(_app, bot, ctx); allowed || err == nil {
		t.Fatalf("membership response for a different user = %v, error = %v", allowed, err)
	}
	expectReply("Unable to verify channel membership")
	wrongAccount.Store(false)
	joined.Store(1)

	indexed := model.File{FileType: model.FileTypeDocument, FileId: "fixture-document-id"}
	if _, err := indexed.Send(bot, 100, &model.SendFileOpts{Caption: "Subtitle ZIP"}); err != nil {
		t.Fatal(err)
	}
	expectReply(indexed.FileId)

	if err := CheckFsubAdmin(bot, contextFor(100, "private", "/checkfsub")); err != nil {
		t.Fatal(err)
	}
	expectReply("✅ Joined First channel\n❌ Join required for Second channel")

	if err := CmdIndex(bot, contextFor(100, "private", "/index")); err != nil {
		t.Fatal(err)
	}
	expectReply("𝖮𝗇𝗅𝗒")
	if err := HealthCommand(bot, contextFor(200, "supergroup", "/health")); err != nil {
		t.Fatal(err)
	}
	expectReply("private chat")
}
