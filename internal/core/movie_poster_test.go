package core

import (
	"github.com/PaulSonOfLars/gotgbot/v2"
	"strings"
	"testing"
)

func TestMoviePosterLink(t *testing.T) {
	caption := "Movie Link In Bio ✅\n\n🎬 𝐌𝐨𝐯𝐢𝐞𝐬 𝐍𝐚𝐦𝐞 : The Hunger Games: Sunrise on the Reaping (2026)\nLanguage : English\n@AutofilterMGbot"
	token := posterToken(caption)
	b := posterKeyboard("AutofilterMGbot", token).InlineKeyboard[0][0]
	if b.Style != "success" || b.Text != "📥 Download Movie" || b.Url != "https://t.me/AutofilterMGbot?start=search_The_Hunger_Games_Sunrise_on_the_Reaping_2026" {
		t.Fatal(b)
	}
	s := parseMovieSearch(strings.ToLower(movieQuery(token)))
	if s.year != "2026" || s.title != "the hunger games sunrise on the reaping" {
		t.Fatal(s)
	}
	if posterToken("The Chaser (2008)\nGenre: Thriller") != "search_The_Chaser_2008" {
		t.Fatal("plain caption")
	}
	if movieQuery("search_The_Hunger_Game_Sunris_on_the_Reapin") != "The Hunger Game Sunris on the Reapin" {
		t.Fatal("legacy link")
	}
	for _, key := range []string{"week_foo", "search_", "search_---", "search_/start", "search_" + strings.Repeat("a", 58)} {
		if movieQuery(key) != "" {
			t.Fatal(key)
		}
	}
}
func TestPosterScope(t *testing.T) {
	m := gotgbot.Message{Chat: gotgbot.Chat{Id: 42, Type: "private"}, From: &gotgbot.User{Id: 42}, Photo: []gotgbot.PhotoSize{{}}, Caption: "The Chaser"}
	if !posterCandidate(&m, true) || posterCandidate(&m, false) {
		t.Fatal("admin check")
	}
	m.ForwardOrigin = gotgbot.MessageOriginChannel{}
	if posterCandidate(&m, true) {
		t.Fatal("channel indexing")
	}
	m.ForwardOrigin = nil
	m.Chat.Type = "group"
	if posterCandidate(&m, true) {
		t.Fatal("group")
	}
}
