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
	if strings.Join(keys, ",") != "kor,mixed,multi,tam" {
		t.Fatal(keys)
	}
	for i, want := range []string{"orig,orig2", "orig3,unknown", "dual,multi", "dub"} {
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
			if i == 3 && (links["🇰🇷 Korean Language Files · 3"] != "" || links["🌐 Multi Audio · 2"] != "") {
				t.Fatal("short page has shortcuts", links)
			}
			if i > 0 && keyboard[len(keyboard)-1][0].CallbackData != backButton("chaser", i-1).CallbackData {
				t.Fatal("missing back", links)
			}
			if i < 3 {
				nav := keyboard[len(keyboard)-1]
				if nav[len(nav)-1].CallbackData != nextButton("chaser", i+1).CallbackData {
					t.Fatal("missing next", links)
				}
			}
			if (i == 0 || i == 1) && (links["🌐 Multi Audio · 2"] != "navg|chaser_2" || links["🇮🇳 Tamil Dubbed · 1"] != "navg|chaser_3") {
				t.Fatal(links)
			}
			if key == "multi" && links["🇰🇷 Korean Language Files · 3"] != "navg|chaser_0" {
				t.Fatal(links)
			}
		}
	}
	pages, keys = audioPages(files, "kor", "tam", 10)
	if len(pages) != 1 || pages[0][0].UniqueId != "dub" {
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
	rows := seriesKeyboard(r, regularMovieGroup, 0, "ExampleBot", cfg)
	var links []string
	for _, row := range rows {
		for _, b := range row {
			if b.Url != "" {
				links = append(links, b.Url)
			}
		}
	}
	if len(links) != 4 {
		t.Fatal(rows)
	}
	for i, index := range []int{2, 3, 1} {
		if links[i+1] != r.Files[0][index:index+1].Process(0, "ExampleBot", cfg)[0][0].Url {
			t.Fatal(rows)
		}
	}
}

func TestSuperbadPackedResults(t *testing.T) {
	f := testDirectFile
	items := autofilter.Files{f("a", "Superbad.2007.English.720p.mkv"), f("b", "Superbad.2007.English.1080p.mkv"), f("c", "[CC].Superbad.2007.UNRATED.720p.BrRip.mkv")}
	for _, id := range []string{"d", "e", "f", "g", "h", "i"} {
		items = append(items, f(id, "Superbad.2007."+id+".mkv"))
	}
	input := []autofilter.Files{items, {f("copy", "Superbad 2007 unrated 720p BrRip.mkv"), f("multi", "Superbad.2007.Dual.Audio.mkv")}}
	for _, original := range []string{"eng", ""} {
		pages, keys := audioPages(distinctRegularPages(input, 10), original, "", 10)
		if len(pages) != 1 || len(pages[0]) != 10 || pages[0][0].UniqueId != "a" || pages[0][2].UniqueId != "c" || pages[0][9].UniqueId != "multi" {
			t.Fatal(pages)
		}
		r := &autofilter.SearchResult{Files: pages, AudioSections: keys, OriginalLanguage: original}
		rows := movieAudioKeyboard(r, 0, "ExampleBot", &config.Config{})
		for _, row := range rows {
			for _, b := range row {
				if strings.Contains(b.Text, "Audio unknown") || strings.HasPrefix(b.CallbackData, "navg|") {
					t.Fatal(b)
				}
			}
		}
	}
}

func TestRegularReleaseIdentity(t *testing.T) {
	a := testDirectFile("one", "Movie.720p.mkv")
	a.FileId = "shared"
	copy := testDirectFile("two", "Renamed.mkv")
	copy.FileId = "shared"
	b := testDirectFile("three", "Movie.720p.mkv")
	b.FileSize++
	c := testDirectFile("four", "Movie.720p.mkv")
	c.Audio = map[string]bool{"eng": true}
	d := testDirectFile("five", "Movie.1080p.mkv")
	e := testDirectFile("six", "Movie.720p.mkv")
	e.MalayalamSubTagged = true
	pages := distinctRegularPages([]autofilter.Files{{a, b}, {copy, c, d, e}}, 3)
	if len(pages) != 2 || len(pages[0]) != 3 || len(pages[1]) != 2 || pages[0][2].UniqueId != "four" {
		t.Fatal(pages)
	}
}

func TestSuperbadReleaseTags(t *testing.T) {
	const stem = "Superbad.2007.UNRATED.720p.BrRip.x264"
	makeFile := func(id, suffix string) autofilter.File {
		f := testDirectFile(id, stem+suffix)
		f.FileSize = 486969180
		return f
	}
	first := makeFile("one", "-GroupA.mkv")
	second := makeFile("two", "-GroupB.mkv")
	legacy := makeFile("old", " GroupC")
	if first.PremiumButtonText() != second.PremiumButtonText() {
		t.Fatal(first.PremiumButtonText(), second.PremiumButtonText())
	}
	pages := distinctRegularPages([]autofilter.Files{{first}, {second, legacy, makeFile("cut", ".Extended.mkv"), makeFile("audio", ".DTS.mkv"), makeFile("other", ".mp4")}}, 10)
	var ids []string
	for _, f := range pages[0] {
		ids = append(ids, f.UniqueId)
	}
	if strings.Join(ids, ",") != "one,cut,audio,other" {
		t.Fatal(ids)
	}
}

func TestTenDaysVisibleDuplicate(t *testing.T) {
	const title = "How To Lose A Guy In 10 Days (2003)"
	first := testDirectFile("a", title+".mkv")
	first.FileSize = 750*1048576 + 440402
	second := testDirectFile("b", "How.To.Lose.A.Guy.In.10.Days.2003.mkv")
	second.FileSize = first.FileSize + 1750
	cfg := &config.Config{}
	input := []autofilter.Files{{first}, {second}}
	label := func(i int) string { return input[i].Process(1, "ExampleBot", cfg)[0][0].Text }
	if label(0) != label(1) || !strings.Contains(label(0), "750.42 MB") {
		t.Fatal(label(0), label(1))
	}
	pages := distinctRegularPages(input, 1)
	if len(pages) != 1 || len(pages[0]) != 1 || pages[0][0].UniqueId != "a" {
		t.Fatal("duplicate rows", len(pages))
	}
	for _, variant := range []string{title + ".mp4", title + ".Extended.mkv", title + ".Tamil.mkv", title + ".720p.mkv", title + ".1080p.mkv", title + ".S01E02.mkv", "How To Lose A Guy In 10 Days (2023).mkv"} {
		other := second
		other.FileName = variant
		if len(distinctRegularPages([]autofilter.Files{{first, other}}, 1)) != 2 {
			t.Fatal(variant)
		}
	}
	second.FileSize += 12000
	if len(distinctRegularPages([]autofilter.Files{{first, second}}, 1)) != 2 {
		t.Fatal("different displayed sizes")
	}
}

func TestIdenticalRoundedSizesKeepAmbiguousVersions(t *testing.T) {
	for _, tc := range []struct {
		name string
		size int64
	}{
		{"Movie.2003.S01E01.mkv", 750 << 20},
		{"Movie.mkv", 750 << 20},
		{"Movie.2003.mkv", 2 << 30},
	} {
		a := testDirectFile("a", tc.name)
		a.FileSize = tc.size
		b := a
		b.UniqueId = "b"
		b.FileSize += 100
		if len(distinctRegularPages([]autofilter.Files{{a, b}}, 1)) != 2 {
			t.Fatal(tc)
		}
	}
}

func TestTenDaysIdenticalButtons(t *testing.T) {
	const title = "How To Lose A Guy In 10 Days (2003)"
	makeMovie := func(id, suffix string, mb int64) autofilter.File {
		f := testDirectFile(id, title+suffix)
		f.FileSize = mb*1048576 + 440402
		return f
	}
	a := makeMovie("a", ".mkv", 750)
	b := makeMovie("b", ".mp4", 750)
	english := makeMovie("eng", ".mkv", 772)
	english.Audio = map[string]bool{"eng": true}
	dual := makeMovie("dual", ".mkv", 750)
	dual.Audio = map[string]bool{"eng": true, "hin": true}
	cfg := &config.Config{}
	files := distinctRegularPages([]autofilter.Files{{english, a}, {b, dual}}, 2)
	if len(files) != 2 || len(files[1]) != 2 {
		t.Fatal("fixture needs two different containers")
	}
	r := &autofilter.SearchResult{UniqueId: "ten", ChatID: 8}
	files, r.Alternates = groupMovieButtons(files)
	r.Files, r.AudioSections = audioPages(files, "eng", "", 3)
	raw, err := json.Marshal(r)
	if err != nil {
		t.Fatal(err)
	}
	var cached autofilter.SearchResult
	if err = json.Unmarshal(raw, &cached); err != nil {
		t.Fatal(err)
	}
	if len(cached.Files) != 1 || len(cached.Files[0]) != 3 {
		t.Fatal(cached.Files)
	}
	rows := movieAudioKeyboard(&cached, 0, "ExampleBot", cfg)
	primary := autofilter.Files{a}.Process(8, "ExampleBot", cfg)[0][0]
	alternate := autofilter.Files{b}.Process(8, "ExampleBot", cfg)[0][0]
	count, menu := 0, false
	for _, row := range rows {
		for _, btn := range row {
			if btn.Text == primary.Text {
				count++
				if btn.Url != primary.Url {
					t.Fatal("primary link changed")
				}
			}
			if btn.CallbackData == "navg|ten_0_alt_0" {
				menu = true
			}
		}
	}
	if count != 1 || !menu {
		t.Fatal(rows)
	}
	more := alternateKeyboard(&cached, 0, 0, "ExampleBot", cfg)
	if len(more) != 2 || more[0][0].Url != alternate.Url || more[1][0].CallbackData != "navg|ten_0" {
		t.Fatal(more)
	}
	if alternateKeyboard(&cached, 0, -1, "ExampleBot", cfg) != nil || alternateKeyboard(&cached, 0, 999999, "ExampleBot", cfg) != nil {
		t.Fatal("bad offset")
	}
}
