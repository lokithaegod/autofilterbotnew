package core

import (
	"errors"
	"slices"
	"testing"

	"github.com/Jisin0/autofilterbot/internal/autofilter"
)

func TestMalayalamSubtitlePriorityAcrossSearchPages(t *testing.T) {
	caption := "Malayalam Subbed"
	audioOnly := "Malayalam Audio"
	makeFile := func(id, name string, caption *string) autofilter.File {
		file := testDirectFile(id, name)
		file.Caption = caption
		return file
	}
	pages := []autofilter.Files{
		{makeFile("audio", "Signal.S01E01.mkv", &audioOnly), makeFile("regular", "Signal.S01E02.mkv", nil)},
		{makeFile("caption", "Signal.S01E03.mkv", &caption), makeFile("marked", "Signal.S01E04.mkv", nil)},
		{makeFile("srt", "Signal.മലയാളം.srt", nil), makeFile("filename", "Signal.S01E05.Malayalam.Subbed.mkv", nil)},
	}
	err := prioritizeMalayalamSubtitles(pages, func(ids []string) (map[string]bool, error) {
		if !slices.Equal(ids, []string{"audio", "regular", "marked"}) {
			t.Errorf("unexpected tag lookup ids %v", ids)
		}
		return map[string]bool{"marked": true}, nil
	})
	if err != nil {
		t.Fatal(err)
	}
	var got []string
	for _, page := range pages {
		if len(page) != 2 {
			t.Fatalf("page size changed: %v", page)
		}
		for _, file := range page {
			got = append(got, file.UniqueId)
		}
	}
	want := []string{"caption", "marked", "filename", "srt", "audio", "regular"}
	if !slices.Equal(got, want) {
		t.Fatalf("got %v, want %v", got, want)
	}
	matches := matchingSubtitleFiles(pages, "all", "all", "all", "msub")
	if len(matches) != 4 || !matches[1].MalayalamSubTagged || matches[3].UniqueId != "srt" {
		t.Fatalf("Malayalam sub shortcut returned %v", matches)
	}
}

func TestMalayalamPriorityStillUsesSavedCaptionWhenTagsUnavailable(t *testing.T) {
	caption := "Malayalam Sub"
	tagged := testDirectFile("caption", "Signal.E03.mkv")
	tagged.Caption = &caption
	pages := []autofilter.Files{{testDirectFile("plain", "Signal.E01.mkv"), tagged}}
	offline := errors.New("tag storage unavailable")
	err := prioritizeMalayalamSubtitles(pages, func([]string) (map[string]bool, error) {
		return nil, offline
	})
	if !errors.Is(err, offline) || pages[0][0].UniqueId != "caption" || pages[0][1].UniqueId != "plain" {
		t.Fatalf("fallback ranking returned %+v (%v)", pages, err)
	}
}

func TestSignalEpisodeOnlyOrderingAndMalayalamShortcut(t *testing.T) {
	caption := "Malayalam Sub"
	tagged := func(name string) autofilter.File {
		f := testDirectFile(name, name)
		f.Caption = &caption
		return f
	}
	pages := []autofilter.Files{
		{tagged("Signal.E09.HDTVRip.mkv"), testDirectFile("other", "Signal.S01E01.mkv")},
		{tagged("Signal.E02.HDTVRip.mkv"), tagged("Signal.E10.HDTVRip.mkv")},
	}
	if !hasEpisodes([]autofilter.Files{{pages[0][0]}}) {
		t.Fatal("episode-only file did not open the series view")
	}
	autofilter.SortEpisodesForQuery(pages, "Signal")
	if err := prioritizeMalayalamSubtitles(pages, func([]string) (map[string]bool, error) { return nil, nil }); err != nil {
		t.Fatal(err)
	}
	var names []string
	for _, page := range pages {
		for _, file := range page {
			names = append(names, file.FileName)
		}
	}
	want := []string{"Signal.E02.HDTVRip.mkv", "Signal.E09.HDTVRip.mkv", "Signal.E10.HDTVRip.mkv", "Signal.S01E01.mkv"}
	if !slices.Equal(names, want) {
		t.Fatalf("ordered files = %v, want %v", names, want)
	}
	rows := filterButtons("signal")
	button := rows[len(rows)-1][0]
	if button.Text != "📜 Malayalam Sub Files 👇" || button.CallbackData != "flt|signal_all_all_all_msub_0" {
		t.Fatalf("unexpected shortcut: %+v", button)
	}
}
