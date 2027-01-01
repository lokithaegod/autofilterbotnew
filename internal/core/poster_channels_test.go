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
	edited       bool
	preview      gotgbot.InlineKeyboardMarkup
	expected     gotgbot.InlineKeyboardMarkup
	destinations []int64
}

func (c *posterClient) RequestWithContext(_ context.Context, _, method string, params map[string]any, _ *gotgbot.RequestOpts) (json.RawMessage, error) {
	switch method {
	case "answerCallbackQuery":
		return json.RawMessage("true"), nil
	case "editMessageReplyMarkup":
		if c.edited {
			return nil, errors.New("message is not modified")
		}
		c.edited = true
		return json.RawMessage(`{"message_id":12}`), nil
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
		if dest == 42 {
			c.preview = params["reply_markup"].(gotgbot.InlineKeyboardMarkup)
			return json.RawMessage(`{"message_id":12}`), nil
		}
		expected := c.expected
		if len(expected.InlineKeyboard) == 0 {
			expected = posterKeyboard("AutofilterMGbot", "search_Test")
		}
		if params["from_chat_id"] != int64(42) || params["message_id"] != int64(12) || params["caption"] != nil || !reflect.DeepEqual(params["reply_markup"], expected) {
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
		"🎬 𝐌𝐨𝐯𝐢𝐞𝐬 𝐍𝐚𝐦𝐞 : Test\nGenre : Drama": {42},
		"Title: Test": {42},
	} {
		c := &posterClient{t: t}
		bot := &gotgbot.Bot{User: gotgbot.User{Username: "AutofilterMGbot"}, BotClient: c}
		m := &gotgbot.Message{From: &bot.User, Chat: gotgbot.Chat{Id: 42, Type: "private"}, MessageId: 12, Caption: caption}
		if err := sendMoviePoster(bot, m); err != nil || !reflect.DeepEqual(c.destinations, want) {
			t.Fatal(caption, err, c.destinations)
		}

		m.ReplyMarkup = &c.preview
		cb := &gotgbot.CallbackQuery{From: gotgbot.User{Id: 42}, Message: m, Data: posterPublishAction}
		if err := confirmPoster(bot, cb, false); err != nil || c.edited || len(c.destinations) != 1 {
			t.Fatal("non-admin publish")
		}
		for i := 0; i < 2; i++ {
			if err := confirmPoster(bot, cb, true); err != nil {
				t.Fatal(err)
			}
		}
		if !reflect.DeepEqual(c.destinations, []int64{42, -101, -102}) {
			t.Fatal(c.destinations)
		}
	}
}

func TestPosterTelegramUpdate(t *testing.T) {
	const payload = `{"update_id":1,"callback_query":{"id":"tap","from":{"id":42},"data":"poster|publish","message":{"date":1700000000,"message_id":12,"chat":{"type":"private","id":42},"from":{"id":77,"is_bot":true},"caption":"Movie Name : Test","photo":[{"file_id":"test"}],"reply_markup":{"inline_keyboard":[[{"text":"📥 Download Movie","url":"https://t.me/AutofilterMGbot?start=search_Test"}],[{"text":"📢 Publish to Both","callback_data":"poster|publish"}]]}}}}`
	var u gotgbot.Update
	if err := json.Unmarshal([]byte(payload), &u); err != nil {
		t.Fatal(err)
	}
	c := &posterClient{t: t}
	bot := &gotgbot.Bot{User: gotgbot.User{Id: 77, Username: "AutofilterMGbot"}, BotClient: c}
	cb := u.CallbackQuery
	cb.From.Id = 43
	if err := confirmPoster(bot, cb, true); err != nil || c.edited || len(c.destinations) != 0 {
		t.Fatal("foreign preview accepted")
	}
	cb.From.Id = 42
	if err := confirmPoster(bot, cb, true); err != nil || !reflect.DeepEqual(c.destinations, []int64{-101, -102}) {
		t.Fatalf("decoded %T destinations %v err %v", cb.Message, c.destinations, err)
	}
}

func TestCheckedMovieList(t *testing.T) {
	text := "Alias Rukmini ✅\nRed Flower 2026✅\nDeluxe 2026 ✅\nDharma.Yuddham.Arambam.2027✅\nPinnale malayalam ✅\nHello Kadhal 2026 ✅\nMilan 2026 ✅\nMayan Chapter 1 ✅"
	keys, e := listKeyboard("AutofilterMGbot", text)
	if e != nil || len(keys.InlineKeyboard) != 8 {
		t.Fatal(e, keys)
	}
	for i, want := range []string{"Alias_Rukmini", "Red_Flower_2026", "Deluxe_2026", "Dharma_Yuddham_Arambam_2027", "Pinnale_malayalam", "Hello_Kadhal_2026", "Milan_2026", "Mayan_Chapter_1"} {
		b := keys.InlineKeyboard[i][0]
		if b.Style != "success" || b.Url != "https://t.me/AutofilterMGbot?start=search_"+want || b.CallbackData != "" {
			t.Fatal(b)
		}
	}
	c := &posterClient{t: t, expected: keys}
	bot := &gotgbot.Bot{User: gotgbot.User{Id: 77, Username: "AutofilterMGbot"}, BotClient: c}
	m := &gotgbot.Message{From: &gotgbot.User{Id: 42}, Chat: gotgbot.Chat{Id: 42, Type: "private"}, MessageId: 12, Text: text}
	if !listCandidate(m, true) || listCandidate(m, false) {
		t.Fatal("access")
	}
	if e := sendMovieList(bot, m); e != nil || len(c.preview.InlineKeyboard) != 9 || !reflect.DeepEqual(c.destinations, []int64{42}) {
		t.Fatal(e, c.destinations)
	}
	m.From = &bot.User
	m.ReplyMarkup = &c.preview
	cb := &gotgbot.CallbackQuery{From: gotgbot.User{Id: 42}, Message: m, Data: posterPublishAction}
	m.Text = "Other ✅"
	if err := confirmPoster(bot, cb, true); err != nil || c.edited {
		t.Fatal("changed preview")
	}
	m.Text = text
	for range 2 {
		if err := confirmPoster(bot, cb, true); err != nil {
			t.Fatal(err)
		}
	}
	if !reflect.DeepEqual(c.destinations, []int64{42, -101, -102}) {
		t.Fatal(c.destinations)
	}
	k, e := listKeyboard("bot", "New releases\nMilan 2026✅\nmilan.2026 ✅")
	if e != nil || len(k.InlineKeyboard) != 1 {
		t.Fatal(k, e)
	}
	for _, bad := range []string{"https://t.me/channel ✅", "✅", "Test ✅ Other ✅", strings.Repeat("x", 65) + "✅"} {
		if _, e := listKeyboard("bot", bad); e == nil {
			t.Fatal(bad)
		}
	}
}
