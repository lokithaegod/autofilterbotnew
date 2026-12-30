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

func TestSeriesPosterLinks(t *testing.T) {
	for _, caption := range []string{
		"Series Name : The Mentalist\n\nMentalist New Episode 14 Malayalam Files Added ✅",
		"New episodes\n📺 𝐒𝐞𝐫𝐢𝐞𝐬 𝐍𝐚𝐦𝐞 : The Mentalist",
		"Web Series Title — The Mentalist",
		"TV Series: The Mentalist",
	} {
		if token := posterToken(caption); token != "search_The_Mentalist" {
			t.Errorf("%q produced %q", caption, token)
		}
	}
	for token, want := range map[string]string{
		"search_Series_Name_The_Mentalist":          "The Mentalist",
		"search_The_Mentalist":                      "The Mentalist",
		"search_TV_Series_Title_The_Mentalist_2008": "The Mentalist 2008",
		"search_web_series_name_THE_MENTALIST":      "THE MENTALIST",
		"search_Series_7_The_Contenders":            "Series 7 The Contenders",
		"search_The_Series_Name":                    "The Series Name",
		"search_Series_Name":                        "",
		"search_Series_Name_/start":                 "",
	} {
		if got := movieQuery(token); got != want {
			t.Errorf("%s produced %q, want %q", token, got, want)
		}
	}
}
