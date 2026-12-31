package core

import (
	"fmt"
	"github.com/Jisin0/autofilterbot/internal/database/mongo"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"net/http"
	"net/http/httptest"
	"path"
	"strings"
	"testing"
	"time"
)

func TestPendingReviewButtons(t *testing.T) {
	p := mongo.PendingReceipt{ID: strings.Repeat("fa", 32), User: 456, Username: "payer", Created: time.Date(2026, 12, 31, 17, 54, 0, 0, time.UTC), File: "secret-file-id"}
	if !strings.Contains(receiptLabel(p), "11:24 PM IST") {
		t.Fatal(receiptLabel(p))
	}
	rows := make([]mongo.PendingReceipt, 9)
	for i := range rows {
		rows[i] = p
	}
	list := pendingList(rows, 0).InlineKeyboard
	if len(list) != 9 || list[8][1].CallbackData != "premium|queue|1" || list[0][0].CallbackData != "premium|view|"+p.Token() {
		t.Fatal(list)
	}
	if len(pendingList(nil, 0).InlineKeyboard) != 1 {
		t.Fatal("empty list")
	}
	actions := receiptKeys(p).InlineKeyboard
	if actions[0][0].CallbackData != "premium|amount|"+p.Token() || actions[0][1].CallbackData != "premium|reject|"+p.Token() {
		t.Fatal(actions)
	}
	for _, row := range append(list, actions...) {
		for _, b := range row {
			if len(b.CallbackData) > 64 || strings.Contains(b.CallbackData, p.File) {
				t.Fatal(b.Text)
			}
		}
	}
}

func TestPendingMedia(t *testing.T) {
	calls := make(chan string, 8)
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		method := path.Base(r.URL.Path)
		if r.FormValue("chat_id") != "1234" || !strings.Contains(r.FormValue("reply_markup"), "premium|amount|") {
			t.Error("incorrect recipient or missing review controls")
		}
		calls <- method
		if r.FormValue("photo") == "expired" {
			w.WriteHeader(400)
			fmt.Fprint(w, `{"ok":false,"error_code":400,"description":"expired"}`)
			return
		}
		if method == "sendMessage" && !strings.Contains(r.FormValue("text"), "Screenshot unavailable") {
			t.Error("no proof warning")
		}
		fmt.Fprint(w, `{"ok":true,"result":{"message_id":1,"date":1,"chat":{"id":1234,"type":"private"}}}`)
	}))
	defer server.Close()
	bot, e := gotgbot.NewBot("123:test", &gotgbot.BotOpts{DisableTokenCheck: true, BotClient: &gotgbot.BaseBotClient{DefaultRequestOpts: &gotgbot.RequestOpts{APIURL: server.URL}}})
	if e != nil {
		t.Fatal(e)
	}
	for _, file := range []string{"photo", "doc", "", "expired"} {
		if e := sendPendingReceipt(bot, 1234, mongo.PendingReceipt{ID: strings.Repeat("ab", 32), User: 100, File: file, Document: file == "doc"}); e != nil {
			t.Fatal(e)
		}
	}
	close(calls)
	var got []string
	for method := range calls {
		got = append(got, method)
	}
	if strings.Join(got, ",") != "sendPhoto,sendDocument,sendMessage,sendPhoto,sendMessage" {
		t.Fatal(got)
	}
}
