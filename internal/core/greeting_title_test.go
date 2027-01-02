package core

import (
	"github.com/PaulSonOfLars/gotgbot/v2"
	"strings"
	"testing"
	"time"
)

func TestGreetingImport(t *testing.T) {
	m := &gotgbot.Message{From: &gotgbot.User{Id: 123}, Chat: gotgbot.Chat{Id: 123, Type: "private"}, Text: "Hello 2007"}
	s := parseMovieSearch(strings.ToLower(m.Text))
	row := privateImport(m, s, false)
	if len(row) != 1 {
		t.Fatal("missing confirmation", s)
	}
	q, ok := takePrivateCheck(row[0].CallbackData, 123, time.Now())
	if !ok || importQuery(q.Title, q.Year, q.Audio) != "hello 2007" {
		t.Fatal(q)
	}
	p := newImportPlan(q.Title, q.Year, q.Audio)
	if p.fileKey("Say.Hello.For.Me.2007.mkv", 500<<20, false) != "" || p.fileKey("Hello.2007.720p.mkv", 500<<20, false) == "" {
		t.Fatal("incorrect provider match")
	}
	for _, raw := range []string{"hello", "hi", "hey", "hello 1234", "hello 20070", "hello malayalam", "hello 2007\n", "test 2007", "thanks 2007"} {
		m.Text = raw
		if privateImport(m, parseMovieSearch(raw), false) != nil {
			t.Fatal(raw)
		}
	}
}
