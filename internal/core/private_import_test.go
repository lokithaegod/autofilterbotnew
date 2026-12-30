package core

import (
	"github.com/PaulSonOfLars/gotgbot/v2"
	"strings"
	"testing"
	"time"
)

func TestPrivateTitleGate(t *testing.T) {
	m := &gotgbot.Message{Chat: gotgbot.Chat{Id: 123, Type: "private"}, From: &gotgbot.User{Id: 123}, Text: "Example Film 2022 Hindi"}
	s := parseMovieSearch(strings.ToLower(m.Text))
	row := privateImport(m, s, false)
	if len(row) != 1 || len(row[0].CallbackData) > 64 || strings.Contains(row[0].CallbackData, "example") {
		t.Fatal(row)
	}
	key := row[0].CallbackData
	if _, ok := takePrivateCheck(key, 124, time.Now()); ok {
		t.Fatal("different user")
	}
	if _, ok := takePrivateCheck(key, 123, time.Now().Add(time.Hour)); ok {
		t.Fatal("expired")
	}
	q, ok := takePrivateCheck(key, 123, time.Now())
	if !ok || q.Title != "example film" || q.Year != "2022" || q.Audio == "" {
		t.Fatal(q)
	}
	if _, ok := takePrivateCheck(key, 123, time.Now()); ok {
		t.Fatal("replay")
	}
	for _, raw := range []string{"sub", "/start", "my UPI payment", "@contact", "hi", "secret 123456", "hello\nfilm"} {
		m.Text = raw
		if privateImport(m, parseMovieSearch(raw), false) != nil {
			t.Fatal(raw)
		}
	}
	m.Text = "Example Film"
	m.ReplyToMessage = &gotgbot.Message{}
	if eligibleDM(m) {
		t.Fatal("conversation reply")
	}
}
func TestLinkedAnonymousComment(t *testing.T) {
	now := time.Now()
	var g linkedDiscussions
	g.replace([2]int64{-123, -456}, now)
	m := &gotgbot.Message{Chat: gotgbot.Chat{Id: -123, Type: "supergroup"}, From: &gotgbot.User{IsBot: true}, SenderChat: &gotgbot.Chat{Id: -123, Type: "supergroup"}, Text: "Gangubai Kathiawadi"}
	if !g.accepts(m, now) {
		t.Fatal("anonymous admin")
	}
	m.IsAutomaticForward = true
	if g.accepts(m, now) {
		t.Fatal("auto forward")
	}
	m.IsAutomaticForward = false
	m.SenderChat.Id = -456
	if g.accepts(m, now) {
		t.Fatal("unrelated send-as")
	}
}
