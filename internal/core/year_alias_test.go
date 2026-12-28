package core

import (
	"errors"
	"github.com/Jisin0/autofilterbot/internal/autofilter"
	"testing"
)

func TestYearAliasMovieSearch(t *testing.T) {
	key, target, ok := parseAliasPair("Hunger games 2026 | the hunger game sunris on the reapin")
	if !ok {
		t.Fatal("could not save alias pair")
	}
	lookup := aliasLookup(func(title string) (string, error) {
		if title == key {
			return target, nil
		}
		if title == "hunger games" {
			return "general", nil
		}
		return "", nil
	})
	for _, raw := range []string{"Hunger games 2026", movieQuery("search_Hunger_Games_2026")} {
		s := parseMovieSearch(normalizeTitleAlias(raw))
		if s.year != "2026" {
			t.Fatal(s)
		}
		search := func(title string) ([]autofilter.Files, error) {
			if title != target {
				t.Fatalf("first candidate %q", title)
			}
			return []autofilter.Files{{mockFile("the.hunger.game.sunris.on.the.reapin.2026.mkv")}}, nil
		}
		pages, err := searchMovieTitles(s.title, lookup.forYear(s.year), search, search)
		if err != nil || pages.title != target || len(pages.regular) != 1 || len(pages.premium) != 1 {
			t.Fatal(pages, err)
		}
		q, ok := requestQuery(raw, s, lookup)
		if !ok || q.Year != "2026" || q.Title != target {
			t.Fatal(q)
		}
	}
	for _, year := range []string{"", "2012"} {
		got, err := resolveTitleAlias("hunger games", lookup.forYear(year))
		if err != nil || got != "general" {
			t.Fatal(year, got, err)
		}
	}
}

func TestYearAliasSelectorsAndErrors(t *testing.T) {
	s := parseMovieSearch("crown files s03e04 2025 tamil")
	lookup := aliasLookup(func(key string) (string, error) {
		if key != "crown files 2025" {
			t.Fatalf("unexpected lookup %q", key)
		}
		return "the crown 2025", nil
	})
	got, err := resolveTitleAlias(s.title, lookup.forYear(s.year))
	if err != nil || got != "the crown s03e04" || s.audio != "tam" {
		t.Fatal(got, s, err)
	}
	failed := errors.New("lookup failure")
	lookup = func(key string) (string, error) {
		if key == "crown files" {
			t.Fatal("unexpected fallback after lookup failure")
		}
		return "", failed
	}
	if _, err := resolveTitleAlias(s.title, lookup.forYear(s.year)); !errors.Is(err, failed) {
		t.Fatal(err)
	}
}
