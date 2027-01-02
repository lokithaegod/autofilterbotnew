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
	title, valid := privateTitle(m, s)
	if !valid {
		t.Fatal("title blocked")
	}
	row := adminRequestButton(m.From.Id, title)
	if len(row) != 1 || !strings.Contains(row[0].Text, "Request Admin to Add Files") || !strings.HasPrefix(row[0].CallbackData, "askadmin|") || len(row[0].CallbackData) > 64 || strings.Contains(row[0].CallbackData, "example") {
		t.Fatal(row)
	}
	key := row[0].CallbackData
	if _, ok := takeReview(key, 124, 124, time.Now()); ok {
		t.Fatal("different user")
	}
	if _, ok := takeReview(key, 123, 123, time.Now().Add(time.Hour)); ok {
		t.Fatal("expired")
	}
	q, ok := takeReview(key, 123, 123, time.Now())
	if !ok || q.Title != "example film" || q.Year != "2022" || q.Audio == "" {
		t.Fatal(q)
	}
	if _, ok := takeReview(key, 123, 123, time.Now()); ok {
		t.Fatal("replay")
	}
	for _, raw := range []string{"sub", "/start", "my UPI payment", "@contact", "hi", "secret 123456", "987 654 3210", "my password is alpha", "OTP 2345", "contact me", "hello\nfilm"} {
		m.Text = raw
		if _, ok := privateTitle(m, parseMovieSearch(raw)); ok {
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
func TestGroupReview(t *testing.T) {
	q, ok := requestQuery("Viswanathan and sons", movieSearch{title: "viswanathan and sons"}, nil)
	if !ok {
		t.Fatal("invalid title")
	}
	row := reviewButton(42, -100123, q)
	if len(row) != 1 || !strings.Contains(row[0].Text, "Request Admin to Add Files") {
		t.Fatal(row)
	}
	token := row[0].CallbackData
	for _, ids := range [][2]int64{{41, -100123}, {42, -100124}, {42, 42}} {
		if _, ok := takeReview(token, ids[0], ids[1], time.Now()); ok {
			t.Fatal(ids)
		}
	}
	if got, ok := takeReview(token, 42, -100123, time.Now()); !ok || got.Title != q.Title {
		t.Fatal(got)
	}
	if _, ok := takeReview(token, 42, -100123, time.Now()); ok {
		t.Fatal("replay")
	}
}
