package core

import (
	"context"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/Jisin0/autofilterbot/internal/autofilter"
	"github.com/Jisin0/autofilterbot/internal/config"
)

func TestSeasonMenuAcrossSections(t *testing.T) {
	f := testDirectFile
	r := &autofilter.SearchResult{UniqueId: "123456789012345", FromUser: 7, ChatID: 7,
		PremiumFiles: []autofilter.Files{{f("mux", "@Cine_budd_y.The.Mentalist.S01E03.720p.mkv")}},
		Files:        []autofilter.Files{{f("four", "The.Mentalist.S02E01.mkv"), f("sub", "The.Mentalist.S01E02.srt")}, {f("one", "The.Mentalist.S01E01.mkv"), f("three", "The.Mentalist.S01E03.mkv")}}}
	groups := seriesGroups(r)
	if len(groups) != 2 || groups[0].number != 1 || len(groups[0].episodes) != 2 || len(groups[0].entries) != 3 || groups[0].entries[0].episode != 1 {
		t.Fatalf("groups %+v", groups)
	}
	if got := gaps(groups[0], 4); !strings.Contains(got, "E02, E04") || !strings.Contains(got, "50.0%") {
		t.Fatal(got)
	}
	if strings.Contains(gaps(groups[0], 0), "%") {
		t.Fatal("cannot assume season end")
	}
	cfg := &config.Config{}
	home := seriesKeyboard(r, -1, 0, "ExampleBot", cfg)
	if len(home) != 5 || !strings.Contains(home[0][0].Text, "2 episodes") {
		t.Fatal(home)
	}
	rows := seriesKeyboard(r, 0, 0, "ExampleBot", cfg)
	if len(rows) != 7 || !strings.Contains(rows[1][0].Text, "S01E01") || !strings.Contains(rows[2][0].Text, "S01E03") || len(rows[2]) != 1 {
		t.Fatal(rows)
	}
	if seriesKeyboard(r, 2, 0, "ExampleBot", cfg) != nil || seriesKeyboard(r, 0, 999999, "ExampleBot", cfg) != nil {
		t.Fatal("bad page accepted")
	}
	if info := premiumInfo(r.PremiumFiles[0][0]); !strings.Contains(info, "720p") || !strings.Contains(info, "S01E03") || strings.Contains(info, "@Cine") {
		t.Fatal(info)
	}
	r.ChatID = -100
	for _, row := range seriesKeyboard(r, 0, 0, "ExampleBot", cfg) {
		for _, btn := range row {
			if strings.HasPrefix(btn.CallbackData, "followtv") || len(btn.CallbackData) > 64 {
				t.Fatal(btn)
			}
		}
	}
}

func TestSeriesAlertDistinctEpisodes(t *testing.T) {
	got := unseenEpisodes([]string{"S01E03", "S01E01", "S01E03", "S02E01"}, []string{"S01E01"})
	if !slices.Equal(got, []string{"S01E03", "S02E01"}) {
		t.Fatal(got)
	}
	if len(unseenEpisodes(got, got)) != 0 {
		t.Fatal("repeated alert")
	}
}

func TestAliasIdeasBoundToAdmin(t *testing.T) {
	titles := []suggestedTitle{{Normal: "game of thrones"}, {Normal: "the walking dead"}}
	if got := ideaTarget("got", titles); got != "game of thrones" {
		t.Fatal(got)
	}
	if got := ideaTarget("aot", []suggestedTitle{{Normal: "aakasam lo oka tara"}}); got != "aakasam lo oka tara" {
		t.Fatal(got)
	}
	key := saveIdea(aliasIdea{1, "got", "game of thrones", time.Now().Add(time.Minute)})
	if _, ok := takeIdea(key, 2); ok {
		t.Fatal("different admin")
	}
	if _, ok := takeIdea(key, 1); !ok {
		t.Fatal("lost idea")
	}
	if _, ok := takeIdea(key, 1); ok {
		t.Fatal("replay")
	}
}

func TestTransferPauseResumeAndStaleControls(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	forwardBatch.Lock()
	forwardBatch.stats = newTransfer(200)
	token := forwardBatch.stats.token
	forwardBatch.cancel = cancel
	forwardBatch.Unlock()
	defer func() {
		forwardBatch.Lock()
		forwardBatch.stats = transferStats{}
		forwardBatch.cancel = nil
		forwardBatch.Unlock()
	}()
	transferUpdate(50, 7, 2)
	if text, _ := forwardPanel("pause", token); !strings.Contains(text, "Paused") || !strings.Contains(text, "25.0%") {
		t.Fatal(text)
	}
	forwardPanel("stop", "old")
	if ctx.Err() != nil {
		t.Fatal("stale stop")
	}
	done := make(chan error, 1)
	go func() { done <- transferGate(ctx) }()
	select {
	case <-done:
		t.Fatal("pause did not block")
	case <-time.After(time.Millisecond * 15):
	}
	forwardPanel("resume", token)
	select {
	case err := <-done:
		if err != nil {
			t.Fatal(err)
		}
	case <-time.After(time.Second):
		t.Fatal("did not resume")
	}
	forwardPanel("pause", token)
	forwardPanel("stop", token)
	if transferGate(ctx) == nil {
		t.Fatal("paused transfer ignored stop")
	}
}

func TestBadGeniusMixedMenu(t *testing.T) {
	f := testDirectFile
	cfg := &config.Config{}
	r := &autofilter.SearchResult{UniqueId: "mixed", ChatID: 7, FromUser: 7,
		PremiumFiles: []autofilter.Files{{f("locked", "Bad.Genius.2017.Mux.mkv")}},
		Files:        []autofilter.Files{{f("ep", "Bad.Genius.S01E01.mkv"), f("sub", "Bad.Genius.2017.srt"), f("ep2", "Bad.Genius.S01E02.mkv")}, {f("unknown", "Bad.Genius.E03.mkv")}}}
	var movies autofilter.Files
	for _, id := range strings.Split("a b c d e f g h i j k", " ") {
		file := f(id, "Bad.Genius.2017.720p."+id+".mkv")
		movies = append(movies, file)
		r.Files[1] = append(r.Files[1], file)
	}
	for _, unlocked := range []bool{true, false} {
		p := premiumSearchKeyboard(r, 0, "ExampleBot", cfg, unlocked)
		if p[2][0].CallbackData != "series|mixed|-1|0" || p[3][1].CallbackData != p[2][0].CallbackData {
			t.Fatal(p)
		}
	}
	first := seriesKeyboard(r, -1, 0, "ExampleBot", cfg)
	if !strings.HasPrefix(first[0][0].Text, "S01E01") || !strings.HasPrefix(first[1][0].Text, "S01E02") || first[2][0].Text != "🎬 Normal Files · 11" || first[13][1].CallbackData != "series|mixed|-2|1" {
		t.Fatal(first)
	}
	second := seriesKeyboard(r, -2, 1, "ExampleBot", cfg)
	if second[4][0].CallbackData != "series|mixed|-2|0" {
		t.Fatal(second)
	}
	got := append(slices.Clone(first[3:13]), second[3])
	for i, row := range movies.Process(7, "ExampleBot", cfg) {
		if got[i][0].Url != row[0].Url {
			t.Fatal(i, got)
		}
	}
	if seriesKeyboard(r, -2, 2, "ExampleBot", cfg) != nil {
		t.Fatal("invalid regular page accepted")
	}
	for _, row := range first {
		if strings.Contains(row[0].Text, "Season 01") || row[0].Text == "📺 Seasons" {
			t.Fatal(row)
		}
	}
}

func TestMerikuttySingleSeason(t *testing.T) {
	f := testDirectFile
	cfg := &config.Config{}
	r := &autofilter.SearchResult{UniqueId: "m", FromUser: 7, ChatID: 7, Files: []autofilter.Files{
		{f("3", "Merikutty.Joseph.Case.Ep.3.Third.Case.S01E03.mkv"), f("pack", "Merikutty.Joseph.Case.S01.720p.MMAX.mkv")},
		{f("1", "Merikutty.Joseph.Case.Ep.1.The.First.Case.S01E01.Ep..mkv"), f("2", "Merikutty Joseph Case Episode 2 Second Case S01E02.mkv"), f("pack2", "Merikutty.Joseph.Case.S01.1080p.MMAX.mkv")}}}
	groups := freeSeriesGroups(r)
	if len(groups) != 1 || groups[0].title != "merikutty joseph case" || len(groups[0].episodes) != 3 {
		t.Fatal(groups)
	}
	rows := seriesKeyboard(r, -1, 0, "ExampleBot", cfg)
	for i, code := range []string{"S01E01", "S01E02", "S01E03"} {
		if !strings.HasPrefix(rows[i][0].Text, code) || rows[i][0].Url == "" {
			t.Fatal(rows)
		}
	}
	if rows[3][0].Text != "🎬 Normal Files · 2" || rows[4][0].Url == "" || rows[5][0].Url == "" {
		t.Fatal(rows)
	}
	r.Files = append(r.Files, autofilter.Files{f("4", "Merikutty.Joseph.Case.Ep.1.The.Return.S02E01.mkv")})
	rows = seriesKeyboard(r, -1, 0, "ExampleBot", cfg)
	if rows[0][0].Text != "Season 01 · 3 episodes" || rows[1][0].Text != "Season 02 · 1 episode" {
		t.Fatal(rows)
	}
	r.Files = append(r.Files, autofilter.Files{f("5", "Another.Series.Ep.1.The.Return.S01E01.mkv")})
	if len(freeSeriesGroups(r)) != 3 {
		t.Fatal("unrelated series merged")
	}
}
func TestSingleSeasonNextPage(t *testing.T) {
	r := &autofilter.SearchResult{UniqueId: "show", Files: []autofilter.Files{{}}}
	for _, n := range []string{"01", "02", "03", "04", "05", "06", "07", "08", "09"} {
		r.Files[0] = append(r.Files[0], testDirectFile(n, "Show.S01E"+n+".mkv"))
	}
	rows := seriesKeyboard(r, -1, 0, "ExampleBot", &config.Config{})
	if rows[8][0].CallbackData != "series|show|0|1" {
		t.Fatal(rows)
	}
	next := seriesKeyboard(r, 0, 1, "ExampleBot", &config.Config{})
	if !strings.HasPrefix(next[0][0].Text, "S01E09") || next[1][0].CallbackData != "series|show|0|0" {
		t.Fatal(next)
	}
}
