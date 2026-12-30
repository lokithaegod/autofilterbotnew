package core

import (
	"context"
	"errors"
	"github.com/Jisin0/autofilterbot/internal/database/mongo"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"testing"
	"time"
)

func TestGroupMissSource(t *testing.T) {
	m := &gotgbot.Message{Chat: gotgbot.Chat{Type: "supergroup", Id: -123}, From: &gotgbot.User{Id: 4}}
	now := time.Now()
	var groups linkedDiscussions
	groups.replace([2]int64{-123, -456}, now)
	for _, id := range []int64{-123, -456, -789, 0} {
		m.Chat.Id = id
		if groups.accepts(m, now) != (id == -123 || id == -456) {
			t.Fatal(id)
		}
	}
	m.Chat.Id = -123
	if groups.accepts(m, now.Add(time.Hour)) {
		t.Fatal("stale mapping")
	}
	m.Chat.Type = "private"
	if groups.accepts(m, now) {
		t.Fatal("private")
	}
	m.Chat.Type = "group"
	m.From.IsBot = true
	if groups.accepts(m, now) {
		t.Fatal("bot")
	}
}
func TestGroupMissLookup(t *testing.T) {
	calls := 0
	q := mongo.RequestTitle{Title: "example", Year: "2003", Audio: "eng", Status: mongo.Pending}
	lookup := func(ctx context.Context, title, year, audio string) error {
		calls++
		if title != q.Title || year != q.Year || audio != q.Audio {
			t.Fatal("lost constraints")
		}
		return nil
	}
	failure := errors.New("db unavailable")
	for _, tc := range []struct {
		found  bool
		err    error
		status string
		want   int
	}{{true, nil, mongo.Pending, 0}, {false, failure, mongo.Pending, 0}, {false, nil, mongo.Ignored, 0}, {false, nil, mongo.Fulfilled, 0}, {false, nil, mongo.Pending, 1}} {
		q.Status = tc.status
		err := lookupGroupMiss(context.Background(), q, func(context.Context, mongo.RequestTitle) (bool, error) { return tc.found, tc.err }, lookup)
		if err != tc.err || calls != tc.want {
			t.Fatal(tc, err, calls)
		}
	}
}

func TestImportMovieIdentity(t *testing.T) {
	for _, tc := range []struct {
		name string
		ok   bool
	}{
		{"[CC].The.Chaser.2008.Korean.720p.mkv", true},
		{"The.Chaser.2008.Korean.srt", false},
		{"The.Chaser.2008.Korean.S01E02.mkv", false},
		{"The.Chaser.2009.Korean.mkv", false},
		{"The.Chaser.2008.Tamil.mp4", false},
		{"The.Chaser.2.2008.Korean.mkv", false},
		{"The.Chaser.Korean.mp4", false},
	} {
		if matchesImport(tc.name, "the chaser", "2008", "kor") != tc.ok {
			t.Error(tc)
		}
	}
	if importQuery("the chaser", "2008", "kor") != "the chaser 2008 Korean" {
		t.Error("query")
	}
	for _, v := range []string{"https://t.me/test", "/start", "hello", "test@example.com", "1234567890", "a\nb"} {
		if importQuery(v, "", "") != "" {
			t.Error(v)
		}
	}
}
