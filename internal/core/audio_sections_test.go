package core

import (
	"context"
	"encoding/json"
	"strings"
	"testing"

	"github.com/Jisin0/autofilterbot/internal/autofilter"
	"github.com/Jisin0/autofilterbot/internal/config"
	"github.com/Jisin0/autofilterbot/internal/model"
)

func TestChaserFreeAudioPages(t *testing.T) {
	const title = "The Chaser"
	caption := "Audio: Korean | Subtitles: Tamil"
	rows := []model.File{
		{UniqueId: "s", FileName: "The.Chaser.2008.English.SRT"},
		{UniqueId: "t", FileName: "The Chaser 2008", OriginalFileName: "The.Chaser.2008.srt"},
		{UniqueId: "u", FileName: "The Chaser 2008 srt"},
		{UniqueId: "dub", FileName: "The.Chaser.2008.Tamil.Dubbed.mkv"},
		{UniqueId: "dual", FileName: "The.Chaser.2008.Korean.Tamil.mkv"},
		{UniqueId: "orig", FileName: "The.Chaser.2008.Korean.720p.mkv"},
		{UniqueId: "orig2", FileName: "The.Chaser.2008.1080p.mkv", Caption: &caption},
		{UniqueId: "orig3", FileName: "The.Chaser.2008.Korean.480p.mkv"},
		{UniqueId: "unknown", FileName: "The.Chaser.2008.mkv"},
		{UniqueId: "multi", FileName: "The.Chaser.Dual.Audio.mkv"},
	}
	files, err := collectSearchFiles(context.Background(), &movieFixtureCursor{rows: rows}, 7, 2, "", func(ids []string) (map[string]bool, error) { return nil, nil }, false)
	if err != nil || !useMovieAudioPages(title, files) {
		t.Fatal(files, err)
	}
	pages, keys := audioPages(files, "kor", "", 2)
	if strings.Join(keys, ",") != "kor,kor,multi,tam,unknown" {
		t.Fatal(keys)
	}
	for i, want := range []string{"orig,orig2", "orig3", "dual,multi", "dub", "unknown"} {
		var ids []string
		for _, f := range pages[i] {
			ids = append(ids, f.UniqueId)
		}
		if strings.Join(ids, ",") != want {
			t.Fatal(i, ids)
		}
	}
	r := &autofilter.SearchResult{UniqueId: "chaser", ChatID: 8, FromUser: 8, Files: pages, AudioSections: keys, OriginalLanguage: "kor"}
	cfg := &config.Config{}
	for _, premium := range []bool{false, true} {
		if premium {
			r.PremiumFiles = []autofilter.Files{{testDirectFile("p", "The.Chaser.Muxed.mkv")}}
			p := premiumSearchKeyboard(r, 0, "ExampleBot", cfg, false)
			if p[2][0].CallbackData != "navg|chaser_0" {
				t.Fatal(p)
			}
		}
		raw, _ := json.Marshal(r)
		var cached autofilter.SearchResult
		if err := json.Unmarshal(raw, &cached); err != nil {
			t.Fatal(err)
		}
		for i, key := range keys {
			keyboard := movieAudioKeyboard(&cached, i, "ExampleBot", cfg)
			var count int
			links := map[string]string{}
			for _, row := range keyboard {
				for _, b := range row {
					if b.Url != "" && strings.Contains(b.Url, "ExampleBot?start=") {
						count++
					}
					links[b.Text] = b.CallbackData
				}
			}
			if count != len(pages[i]) {
				t.Fatal(key, count, keyboard)
			}
			if key == "kor" && (links["🌐 Multi Audio · 2"] != "navg|chaser_2" || links["🇮🇳 Tamil Dubbed · 1"] != "navg|chaser_3") {
				t.Fatal(links)
			}
			if key != "kor" && links["🇰🇷 Korean Language Files · 3"] != "navg|chaser_0" {
				t.Fatal(links)
			}
		}
	}
	_, keys = audioPages(files, "kor", "tam", 10)
	if keys[0] != "tam" {
		t.Fatal(keys)
	}
	if strings.Contains(audioSectionName("tam", "tam"), "Dubbed") {
		t.Fatal("native Tamil mislabeled")
	}
}

func TestMixedMovieAudioSections(t *testing.T) {
	f := testDirectFile
	r := &autofilter.SearchResult{UniqueId: "mix", OriginalLanguage: "kor", Files: []autofilter.Files{{
		f("ep", "Show.S01E01.mkv"), f("dub", "Show.2020.Tamil.mkv"), f("orig", "Show.2020.Korean.mkv"), f("both", "Show.Dual.Audio.mkv"),
	}}}
	cfg := &config.Config{}
	for page, index := range []int{2, 3, 1} {
		rows := seriesKeyboard(r, regularMovieGroup, page, "ExampleBot", cfg)
		var links []string
		for _, row := range rows {
			for _, b := range row {
				if b.Url != "" {
					links = append(links, b.Url)
				}
			}
		}
		if len(links) != 2 || links[1] != r.Files[0][index:index+1].Process(0, "ExampleBot", cfg)[0][0].Url {
			t.Fatalf("wrong page %d: %v", page, rows)
		}
	}
}
