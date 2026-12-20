package core

import (
	"slices"
	"testing"

	"github.com/Jisin0/autofilterbot/internal/autofilter"
	"github.com/Jisin0/autofilterbot/internal/config"
)

func TestHarryPotterDirectSections(t *testing.T) {
	files := autofilter.Files{
		testDirectFile("extra", "Harry.Potter.20th.Anniversary.720p.mkv"),
		testDirectFile("8", "Harry Potter 7-2 (2011) 720p.mkv"),
		testDirectFile("2", "Harry.Potter.and.the.Chamber.of.Secrets.720p.mkv"),
		testDirectFile("1-2k", "Harry Potter 1 2K.mkv"),
		testDirectFile("7", "Harry Potter and the Deathly Hallows Part I 2010.mkv"),
		testDirectFile("1-720", "Harry Potter and the Sorcerer's Stone 720p.mkv"),
		testDirectFile("1-1080", "Harry_Potter_and_the_Philosophers_Stone_1080p.mkv"),
	}
	var ordered []string
	for _, entry := range organizeDirectFranchise(files) {
		ordered = append(ordered, entry.file.UniqueId)
	}
	want := []string{"1-720", "1-1080", "1-2k", "2", "7", "8", "extra"}
	if !slices.Equal(ordered, want) {
		t.Fatalf("order = %v, want %v", ordered, want)
	}
	groups := directMovieGroups{RegularVideos: files, TamilVideos: files}
	for _, kind := range []string{"en", "ta"} {
		keyboard := directFileKeyboard("abcdefghijklmno", groups, kind, 0, 1, "AutofilterMGbot", &config.Config{})
		if keyboard[1][0].Text != "🎬 Harry Potter 1" || keyboard[5][0].Text != "🎬 Harry Potter 2" {
			t.Fatalf("%s: expected movie headers before file rows, got %v", kind, keyboard)
		}
	}
}

func TestNumberedFranchiseAcrossLanguageSections(t *testing.T) {
	regular := autofilter.Files{
		testDirectFile("first", "Shrek.2001.1080p.mkv"),
		testDirectFile("first-low", "Shrek.720p.mkv"),
	}
	tamil := autofilter.Files{
		testDirectFile("third", "Shrek III 2007 Tamil 1080p.mkv"),
		testDirectFile("second", "Shrek 2 2004 Tamil 720p.mkv"),
	}
	franchise := findNumberedFranchise("shrek", regular, tamil)
	if franchise.title != "Shrek" || franchise.entries(regular)[0].file.UniqueId != "first-low" || franchise.entries(tamil)[0].part != 2 {
		t.Fatalf("unexpected franchise grouping: %+v", franchise)
	}
	if f := findNumberedFranchise("shrek", regular, nil); f.title != "" {
		t.Fatal("one film in multiple resolutions must not become a franchise")
	}
	if f := findNumberedFranchise("shrek 2", tamil, nil); f.title != "" {
		t.Fatal("a specific sequel search must not infer another franchise")
	}
	groups := directMovieGroups{RegularVideos: regular, TamilVideos: tamil}
	keyboard := directFileKeyboard("abcdefghijklmno", groups, "ta", 0, 1, "AutofilterMGbot", &config.Config{}, "", "shrek")
	if keyboard[1][0].Text != "🎬 Shrek 2" || keyboard[3][0].Text != "🎬 Shrek 3" {
		t.Fatalf("wrong Tamil film headers: %v", keyboard)
	}
}

func TestTransformersMixedMovieAndEpisodeResults(t *testing.T) {
	pages := []autofilter.Files{{
		testDirectFile("episode", "Transformers.War.for.Cybertron.S03E06.720p.mkv"),
		testDirectFile("rise", "Transformers.Rise.of.the.Beasts.2023.720p.mkv"),
		testDirectFile("knight", "Transformers.The.Last.Knight.2017.1080p.mkv"),
		testDirectFile("first", "Transformers.2007.720p.mkv"),
		testDirectFile("dub", "Transformers_4_Age_of_Extinction_2014_720p_Tamil.mkv"),
	}}
	if !hasMixedMovieFranchise("transformers", pages) {
		t.Fatal("movies should qualify when episodes are also present")
	}
	pages[0][4].File.FileType = "video"
	groups := groupDirectMovieFiles(pages, nil)
	if len(groups.Episodes) != 1 || len(groups.TamilVideos) != 1 || len(groups.regular()) != 3 {
		t.Fatalf("incorrect section membership: %+v", groups)
	}
	f := findNumberedFranchise("transformers", groups.regular(), groups.TamilVideos)
	entries := f.entries(groups.regular())
	if len(entries) != 3 || entries[0].part != 1 || entries[1].part != 5 || entries[2].part != 7 {
		t.Fatalf("incorrect release order: %+v", entries)
	}
	keyboard := directFileKeyboard("abcdefghijklmno", groups, "tv", 0, 1, "AutofilterMGbot", &config.Config{}, "", "transformers")
	if keyboard[0][0].Text != "📺 TV Episodes (1)" {
		t.Fatalf("missing TV section: %v", keyboard)
	}
}
