package core

import (
	"slices"
	"testing"

	"github.com/Jisin0/autofilterbot/internal/autofilter"
	"github.com/Jisin0/autofilterbot/internal/config"
)

func TestKoreanShortcutFollowsMalayalamFiles(t *testing.T) {
	malayalam := testDirectFile("mal", "Signal.E02.Malayalam.Sub.mkv")
	korean := testDirectFile("kor", "Signal.S01E03.Korean.mkv")
	korean.Audio = detectedAudio(korean.File, false)
	regular := testDirectFile("regular", "Signal.E01.mkv")
	subtitles := testDirectFile("srt", "Signal.S01.Korean.Subtitles.srt")
	subtitles.Audio = detectedAudio(subtitles.File, false)
	pages := []autofilter.Files{{regular, korean, malayalam, subtitles}}
	if err := prioritizeMalayalamSubtitles(pages, func([]string) (map[string]bool, error) { return nil, nil }, "kor"); err != nil {
		t.Fatal(err)
	}
	rows := searchFileRows("signal", "kor", pages[0], true, 123, "AutofilterMGbot", &config.Config{})
	if len(rows) != 6 || rows[0][0].Url == "" || rows[1][0].Text != "🇰🇷 Korean Language Files 👇" ||
		rows[1][0].Style != "primary" || rows[1][0].CallbackData != "flt|signal_all_kor_all_all_0" {
		t.Fatalf("unexpected keyboard: %+v", rows)
	}
	var ids []string
	for _, file := range pages[0] {
		ids = append(ids, file.UniqueId)
	}
	if !slices.Equal(ids, []string{"mal", "kor", "regular", "srt"}) {
		t.Fatalf("unexpected priority order: %v", ids)
	}
	matches := matchingSubtitleFiles(pages, "all", "kor", "all", "all")
	if len(matches) != 1 || matches[0].UniqueId != "kor" {
		t.Fatalf("unexpected Korean audio results: %+v", matches)
	}
	if got := searchFileRows("signal", "kor", pages[0][:1], false, 123, "AutofilterMGbot", &config.Config{}); len(got) != 1 {
		t.Fatalf("Korean shortcut should follow the remaining Malayalam pages: %+v", got)
	}
}

func TestKoreanCaptionAudioAndSubtitlesAreSeparate(t *testing.T) {
	for _, tc := range []struct {
		caption string
		want    bool
	}{
		{"Audio: Korean | Subtitles: Malayalam", true},
		{"Subtitles: Korean", false},
		{"Audio: English | Korean Subbed", false},
		{"Audio: 한국어", true},
	} {
		file := testDirectFile("file", "Signal.S01E03.mkv")
		file.Caption = &tc.caption
		if got := matchesAudio(file.File, "kor", false); got != tc.want {
			t.Errorf("%q Korean audio = %v, want %v", tc.caption, got, tc.want)
		}
	}
}
