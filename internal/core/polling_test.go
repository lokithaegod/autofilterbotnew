package core

import (
	"fmt"
	"net/http"
	"net/http/httptest"
	"path"
	"sync/atomic"
	"testing"
	"time"

	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
	"github.com/PaulSonOfLars/gotgbot/v2/ext/handlers"
	"github.com/PaulSonOfLars/gotgbot/v2/ext/handlers/filters/message"
)

func TestPollingPreservesQueueAndTracksHealth(t *testing.T) {
	var firstPoll atomic.Bool
	received := make(chan string, 1)
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch path.Base(r.URL.Path) {
		case "deleteWebhook":
			if r.FormValue("drop_pending_updates") == "true" {
				t.Error("startup would discard queued updates")
			}
			fmt.Fprint(w, `{"ok":true,"result":true}`)
		case "getUpdates":
			if firstPoll.CompareAndSwap(false, true) {
				fmt.Fprint(w, `{"ok":true,"result":[{"update_id":1,"message":{"message_id":1,"date":1,"chat":{"id":-10001,"type":"supergroup","title":"Fixture"},"text":"Omniscient Reader: The Prophecy (2025)"}}]}`)
				return
			}
			fmt.Fprint(w, `{"ok":true,"result":[]}`)
		default:
			t.Errorf("unexpected Bot API method %s", path.Base(r.URL.Path))
			w.WriteHeader(http.StatusNotFound)
		}
	}))
	defer server.Close()

	base := &gotgbot.BaseBotClient{DefaultRequestOpts: &gotgbot.RequestOpts{APIURL: server.URL}}
	client := &pollingClient{BotClient: base}
	if client.healthy(time.Now()) {
		t.Fatal("polling should be unhealthy before the first successful poll")
	}
	bot, err := gotgbot.NewBot("123:test", &gotgbot.BotOpts{DisableTokenCheck: true, BotClient: client})
	if err != nil {
		t.Fatal(err)
	}
	dispatcher := ext.NewDispatcher(nil)
	dispatcher.AddHandler(handlers.NewMessage(message.Supergroup, func(_ *gotgbot.Bot, ctx *ext.Context) error {
		received <- ctx.Message.Text
		return nil
	}))
	updater := ext.NewUpdater(dispatcher, nil)
	opts := botPollingOptions()
	if err := updater.StartPolling(bot, opts); err != nil {
		t.Fatal(err)
	}
	defer updater.Stop()

	select {
	case got := <-received:
		if got != "Omniscient Reader: The Prophecy (2025)" {
			t.Fatalf("unexpected queued group update: %q", got)
		}
	case <-time.After(2 * time.Second):
		t.Fatal("queued group update was not dispatched")
	}
	if !client.healthy(time.Now()) {
		t.Fatal("a successful poll should count as healthy")
	}
	if client.healthy(time.Now().Add(time.Minute + time.Second)) {
		t.Fatal("a stale Telegram poll should be unhealthy")
	}
}
