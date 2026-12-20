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
