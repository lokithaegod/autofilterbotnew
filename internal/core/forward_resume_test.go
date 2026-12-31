package core

import (
	"context"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"testing"
	"time"

	"github.com/Jisin0/autofilterbot/internal/app"
	"github.com/Jisin0/autofilterbot/internal/database/mongo"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
	"go.mongodb.org/mongo-driver/bson/primitive"
	"go.uber.org/zap"
)

func TestAccountRestart(t *testing.T) {
	if os.Getenv("REQUEST_TEST_MONGO") != "1" {
		t.Skip("requires isolated mongod")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	log := zap.NewNop()
	db, err := mongo.NewClient(ctx, "mongodb://127.0.0.1:27189", log, mongo.NewClientOpts{DatabaseName: "test_restart_" + primitive.NewObjectID().Hex()})
	if err != nil {
		t.Fatal(err)
	}
	defer db.Shutdown()
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.FormValue("chat_id") != "101" {
			t.Error("unexpected status recipient")
		}
		fmt.Fprint(w, `{"ok":true,"result":{"message_id":1,"chat":{"id":101,"type":"private"},"date":1}}`)
	}))
	defer server.Close()
	bot, err := gotgbot.NewBot("123:test", &gotgbot.BotOpts{DisableTokenCheck: true, BotClient: &gotgbot.BaseBotClient{DefaultRequestOpts: &gotgbot.RequestOpts{APIURL: server.URL}}})
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv("APP_ID", "123")
	t.Setenv("APP_HASH", "fake")
	t.Setenv("FORWARD_ACCOUNT_SESSION", "fake")
	old := _app
	first, shutdown := context.WithCancel(ctx)
	_app = &Core{App: app.App{DB: db, Bot: bot, Log: log, Admins: []int64{101}}, Ctx: first}
	defer func() { shutdown(); waitForwardShutdown(); _app = old }()
	until := time.Now().Add(time.Hour)
	if e := db.SaveAccountForwardWait(ctx, 101, until); e != nil {
		t.Fatal(e)
	}
	m := &gotgbot.Message{MessageId: 80, Chat: gotgbot.Chat{Id: 101, Type: "private"}, From: &gotgbot.User{Id: 101}, Text: "/forwardaccount -1000000000002 all https://t.me/c/1/158096 delay=20"}
	if e := ForwardAccount(bot, ext.NewContext(bot, &gotgbot.Update{Message: m}, nil)); e != nil {
		t.Fatal(e)
	}
	wait := func() {
		t.Helper()
		for i := 0; i < 150; i++ {
			forwardBatch.Lock()
			ok := forwardBatch.waitReason == "Telegram FloodWait" && forwardBatch.waitUntil.UnixMilli() == until.UnixMilli()
			forwardBatch.Unlock()
			if ok {
				return
			}
			time.Sleep(10 * time.Millisecond)
		}
		t.Fatal("missing saved FloodWait")
	}
	wait()
	shutdown()
	waitForwardShutdown()
	second, stop := context.WithCancel(ctx)
	defer stop()
	restoreForwardJob(second, bot)
	wait()
	forwardPanel("pause", "")
	stop()
	waitForwardShutdown()
	restoreForwardJob(ctx, bot)
	if s, _ := forwardPanel("status", ""); !strings.Contains(s, "Paused") {
		t.Fatal(s)
	}
	forwardPanel("resume", "")
	wait()
	forwardPanel("stop", "")
	waitForwardShutdown()
	restoreForwardJob(ctx, bot)
	if _, buttons := forwardPanel("status", ""); len(buttons) > 0 {
		t.Fatal("stop not durable")
	}
}
