package autofilter

import (
	"github.com/Jisin0/autofilterbot/internal/model"
	"testing"
)

func TestMentalistEpisodeVariants(t *testing.T) {
	for _, tag := range []string{"S.01E10", "S01.E10", "S.01.E.10", "S01 E10", "Season 01 Episode 10", "1x10", "s01e10", "s 01 e 10"} {
		name := "@Cine_budd_y.The.Mentalist." + tag + ".720p.BluRay.x264.mkv"
		f := File{File: model.File{FileName: name, FileSize: 314478428}}
		if got := f.PremiumButtonText(); got != "S01E10 · 299.91 MB · The Mentalist · 720p BluRay x264" {
			t.Errorf("%s: %s", tag, got)
		}
		if got := f.episodeButtonText("File"); got != "S01E10 · File" {
			t.Error(got)
		}
		for _, n := range []string{name, tag + ".The.Mentalist.720p.mkv"} {
			title, s, e, ok := EpisodeInfo(n)
			if !ok || title != "the mentalist" || s != 1 || e != 10 {
				t.Errorf("%s: %s %d %d", n, title, s, e)
			}
		}
		if f.FileName != name {
			t.Fatal("modified filename")
		}
	}
	for _, n := range []string{"Film.1920x1080.mkv", "Film.2020.1080p.x265.mkv", "Film.S01E1000.mkv", "Film.S.01E10p.mkv", "Film.Season.1.Complete.zip"} {
		if IsEpisode(n) || episodeButtonCode(n) != "" {
			t.Error(n)
		}
	}
}
func TestMixedEpisodePages(t *testing.T) {
	f := func(tag string) File { return File{File: model.File{FileName: "The.Mentalist." + tag + ".mkv"}} }
	pages := []Files{{f("S.01E10"), f("Season 02 Episode 1"), f("S01 E11")}, {f("1x09"), f("S.01.E.02"), f("S01.E01")}}
	SortSearchResults(pages, "the mentalist")
	for i, want := range []string{"S01E01", "S01E02", "S01E09", "S01E10", "S01E11", "S02E01"} {
		if got := episodeButtonCode(pages[i/3][i%3].FileName); got != want {
			t.Fatal(i, got, want)
		}
	}
}
