package core

import (
	"testing"

	"github.com/Jisin0/autofilterbot/internal/autofilter"
	"github.com/Jisin0/autofilterbot/internal/button"
	"github.com/Jisin0/autofilterbot/internal/model"
	"github.com/Jisin0/autofilterbot/internal/model/message"
)

func TestSurpriseMovieEligibility(t *testing.T) {
	file := func(id, name string) autofilter.File {
		return autofilter.File{File: model.File{UniqueId: id, FileName: name}}
	}
	files := autofilter.Files{
		file("one", "Hoppers.2026.720p.mkv"),
		file("two", "Hoppers.2026.1080p.mkv"),
		file("three", "Signal.2016.S01E02.mkv"),
		file("four", "Signal.2016.S01.Complete.mkv"),
		file("five", "Goat.2026.720p.mkv"),
		file("six", "Hoppers.2026.Malayalam.srt"),
		file("seven", "Another.Movie.2025.Malayalam.srt"),
		file("eight", "Secret.Movie.2025.720p.mkv"),
	}
	files[7].Hidden = true
	all := surpriseMovies(files, nil, false, "")
	if len(all) != 2 || all[0].title.Query != "Hoppers 2026" || all[1].title.Query != "Goat 2026" {
		t.Fatalf("unexpected all-movies picks: %+v", all)
	}
	subbed := surpriseMovies(files, nil, true, "")
	if len(subbed) != 1 || subbed[0].title.Query != "Hoppers 2026" {
		t.Fatalf("a subtitled pick must have an indexed video: %+v", subbed)
	}
	reroll := surpriseMovies(files, map[string]bool{"five": true}, true, all[0].key)
	if len(reroll) != 1 || reroll[0].title.Query != "Goat 2026" {
		t.Fatalf("reroll should skip the previous title and recognize a manual tag: %+v", reroll)
	}
}

func TestSurpriseWelcomePreservesCustomButtons(t *testing.T) {
	var original [2][]button.InlineKeyboardButton
	original[0] = []button.InlineKeyboardButton{{Text: "Join"}}
	msg := &message.Message{Keyboard: original[:1]}
	addSurpriseButton(msg, "private")
	if len(msg.Keyboard) != 2 || msg.Keyboard[0][0].Text != "Join" ||
		msg.Keyboard[1][0].CallbackData != "surprise|all" || original[1] != nil {
		t.Fatalf("unexpected welcome keyboard: %+v", msg.Keyboard)
	}
}
