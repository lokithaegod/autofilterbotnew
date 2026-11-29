package core

import (
	"encoding/json"
	"testing"

	"github.com/Jisin0/autofilterbot/internal/autofilter"
	"github.com/Jisin0/autofilterbot/internal/config"
)

func TestOriginalLanguageIdentifiesSeriesByTitleAndYear(t *testing.T) {
	var tv []tvLanguageMatch
	err := json.Unmarshal([]byte(`[
		{"show":{"name":"The Mentalist","premiered":"2008-09-23","language":"English"}},
		{"show":{"name":"Signal","premiered":"2016-01-22","language":"Korean"}},
		{"show":{"name":"Signal","premiered":"2019-10-23","language":"Chinese"}},
		{"show":{"name":"The Signal","premiered":"2024-03-07","language":"German"}}
	]`), &tv)
	if err != nil {
		t.Fatal(err)
	}
	signal := originalTitleFromSearch(parseMovieSearch("Signal S01"), []autofilter.Files{{
		testDirectFile("signal", "Signal.2016.S01E03.mkv"),
		testDirectFile("other", "Ted.Lasso.S02E06.The.Signal.1080p.mkv"),
	}})
	if !signal.series || signal.year != "2016" || selectTVLanguage(signal, tv) != "kor" {
		t.Fatalf("Signal metadata query = %+v", signal)
	}
	if got := selectTVLanguage(originalTitle{title: "signal", series: true}, tv); got != "" {
		t.Fatalf("ambiguous Signal result = %q", got)
	}
	mentalist := originalTitleFromSearch(parseMovieSearch("The Mentalist S01E01"), []autofilter.Files{{
		testDirectFile("episode", "The.Mentalist.S01E01.Pilot.mkv"),
	}})
	if got := selectTVLanguage(mentalist, tv); got != "eng" {
		t.Fatalf("The Mentalist detected %q", got)
	}
}

func TestOriginalLanguageShortcutDoesNotLabelUnverifiedFiles(t *testing.T) {
	episode := testDirectFile("episode", "The.Mentalist.S01E01.Pilot.mkv")
	for _, tc := range []struct {
		language string
		header   bool
	}{
		{"eng", true}, {"", false},
	} {
		rows := searchFileRows("mentalist", tc.language, autofilter.Files{episode}, true, 123, "AutofilterMGbot", &config.Config{})
		if tc.header {
			if len(rows) != 3 || rows[0][0].Text != "🇬🇧 English Language Files 👇" ||
				rows[0][0].CallbackData != "flt|mentalist_all_eng_all_all_0" || rows[1][0].Text != "Other files" {
				t.Fatalf("incorrect English layout: %+v", rows)
			}
		} else if len(rows) != 1 || rows[0][0].Url == "" {
			t.Fatalf("unknown original language must use an ordinary file list: %+v", rows)
		}
	}
}

func TestFilmLanguageNeedsSingleOrPreferredClaim(t *testing.T) {
	var claims []filmLanguageClaim
	err := json.Unmarshal([]byte(`[
		{"rank":"normal","mainsnak":{"datavalue":{"value":{"id":"Q1860"}}}},
		{"rank":"normal","mainsnak":{"datavalue":{"value":{"id":"Q9176"}}}}
	]`), &claims)
	if err != nil {
		t.Fatal(err)
	}
	if got := selectFilmLanguage(claims); got != "" {
		t.Fatalf("ambiguous film language = %q", got)
	}
	claims[1].Rank = "preferred"
	if got := selectFilmLanguage(claims); got != "kor" {
		t.Fatalf("preferred film language = %q", got)
	}
}
