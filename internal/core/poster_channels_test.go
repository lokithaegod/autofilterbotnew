package core

import (
	"context"
	"encoding/json"
	"errors"
	"reflect"
	"strings"
	"testing"

	"github.com/PaulSonOfLars/gotgbot/v2"
)

type posterClient struct {
	gotgbot.BotClient
	t            *testing.T
	failFirst    bool
	destinations []int64
}

func (c *posterClient) RequestWithContext(_ context.Context, _, method string, params map[string]any, _ *gotgbot.RequestOpts) (json.RawMessage, error) {
	switch method {
	case "sendMessage":
		if params["chat_id"] != int64(42) {
			c.t.Fatal("public status message")
		}
		return json.RawMessage(`{"message_id":100}`), nil
	case "getChat":
		switch params["chat_id"] {
		case "@Cine_budd_y":
			return json.RawMessage(`{"id":-101,"type":"channel"}`), nil
		case "@cinebuddy2nd":
			return json.RawMessage(`{"id":-102,"type":"channel"}`), nil
		}
	case "copyMessage":
		dest := params["chat_id"].(int64)
		c.destinations = append(c.destinations, dest)
		if params["from_chat_id"] != int64(42) || params["message_id"] != int64(12) || params["caption"] != nil || !reflect.DeepEqual(params["reply_markup"], posterKeyboard("AutofilterMGbot", "search_Test")) {
			c.t.Fatal(params)
		}
		if dest == -101 && c.failFirst {
			return nil, errors.New("no post permission")
		}
		return json.RawMessage(`{"message_id":99}`), nil
	}
	c.t.Fatal(method)
	return nil, nil
}
func TestPosterChannels(t *testing.T) {
	for _, fail := range []bool{false, true} {
		c := &posterClient{t: t, failFirst: fail}
		status := publishPosterChannels(&gotgbot.Bot{BotClient: c}, 42, 12, posterKeyboard("AutofilterMGbot", "search_Test"))
		if !reflect.DeepEqual(c.destinations, []int64{-101, -102}) || !strings.Contains(status, "https://t.me/cinebuddy2nd/99") || strings.Contains(status, "https://t.me/Cine_budd_y/99") == fail || strings.Contains(status, "⚠️") != fail {
			t.Fatal(status, c.destinations)
		}
	}
}

func TestPosterPublishScope(t *testing.T) {
	for caption, want := range map[string][]int64{
		"Test": {42},
		"🎬 𝐌𝐨𝐯𝐢𝐞𝐬 𝐍𝐚𝐦𝐞 : Test\nGenre : Drama": {42, -101, -102},
		"Title: Test": {42, -101, -102},
	} {
		c := &posterClient{t: t}
		bot := &gotgbot.Bot{User: gotgbot.User{Username: "AutofilterMGbot"}, BotClient: c}
		m := &gotgbot.Message{Chat: gotgbot.Chat{Id: 42, Type: "private"}, MessageId: 12, Caption: caption}
		if err := sendMoviePoster(bot, m); err != nil || !reflect.DeepEqual(c.destinations, want) {
			t.Fatal(caption, err, c.destinations)
		}
	}
}
