package core

import (
	"testing"
	"time"

	"github.com/PaulSonOfLars/gotgbot/v2"
)

func TestSubtitleReplyIsRestrictedToOwnerAndPrompt(t *testing.T) {
	muxer := newSubtitleMuxer("123")
	muxer.job = subtitleJob{promptID: 10, expires: time.Now().Add(time.Minute)}
	reply := gotgbot.Message{
		Chat:           gotgbot.Chat{Type: "private"},
		From:           &gotgbot.User{Id: 123},
		ReplyToMessage: &gotgbot.Message{MessageId: 10},
		Document:       &gotgbot.Document{FileName: "movie.srt"},
	}
	if !muxer.isSubtitleReply(&reply) {
		t.Fatal("the owner's private document reply should match")
	}
	reply.From = &gotgbot.User{Id: 456}
	if muxer.isSubtitleReply(&reply) {
		t.Fatal("another user must not match")
	}
	reply.From = &gotgbot.User{Id: 123}
	reply.Chat.Type = "supergroup"
	if muxer.isSubtitleReply(&reply) {
		t.Fatal("a group reply must not match")
	}
	reply.Chat.Type = "private"
	reply.ReplyToMessage = &gotgbot.Message{MessageId: 11}
	if muxer.isSubtitleReply(&reply) {
		t.Fatal("a reply to a different message must not match")
	}
}
