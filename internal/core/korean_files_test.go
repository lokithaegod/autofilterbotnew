package core

import (
	"strings"
	"testing"

	"github.com/Jisin0/autofilterbot/internal/autofilter"
	"github.com/Jisin0/autofilterbot/internal/config"
)

func TestKoreanShortcutAndVisibleAudioLabel(t *testing.T) {
	malayalam := testDirectFile("mal", "Signal.E02.Malayalam.Sub.mkv")
	korean := testDirectFile("kor", "Signal.S01E03.Korean.mkv")
	korean.Audio = detectedAudio(korean.File, false)
	regular := testDirectFile("regular", "Signal.E01.mkv")
	subtitles := testDirectFile("srt", "Signal.S01.Korean.Subtitles.srt")
	subtitles.Audio = detectedAudio(subtitles.File, false)
	pages := []autofilter.Files{{regular, korean, malayalam, subtitles}}
	rows := searchFileRows("signal", "kor", pages[0], true, 123, "AutofilterMGbot", &config.Config{})
	if len(rows) != 5 || rows[0][0].Text != "🇰🇷 Korean Language Files 👇" ||
		rows[0][0].Style != "primary" || rows[0][0].CallbackData != "flt|signal_all_kor_all_all_0" ||
		!strings.HasPrefix(rows[2][0].Text, "S01E03 · Korean · ") {
		t.Fatalf("unexpected keyboard: %+v", rows)
	}
	matches := matchingSubtitleFiles(pages, "all", "kor", "all", "all")
	if len(matches) != 1 || matches[0].UniqueId != "kor" {
		t.Fatalf("unexpected Korean audio results: %+v", matches)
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
