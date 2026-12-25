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
	home := seriesKeyboard(r, groups, -1, 0, "ExampleBot", cfg, false)
	if len(home) != 5 || !strings.Contains(home[0][0].Text, "2 episodes") {
		t.Fatal(home)
	}
	rows := seriesKeyboard(r, groups, 0, 0, "ExampleBot", cfg, false)
	if !strings.HasPrefix(rows[2][0].Text, "🔒") || rows[2][1].CallbackData != "muxinfo|123456789012345|0|0" || rows[2][0].Url != premiumSearchKeyboard(r, 0, "ExampleBot", cfg, true)[1][0].Url {
		t.Fatal(rows)
	}
	if seriesKeyboard(r, groups, 2, 0, "ExampleBot", cfg, true) != nil || seriesKeyboard(r, groups, 0, 999999, "ExampleBot", cfg, true) != nil {
		t.Fatal("bad page accepted")
	}
	if info := premiumInfo(r.PremiumFiles[0][0]); !strings.Contains(info, "720p") || !strings.Contains(info, "S01E03") || strings.Contains(info, "@Cine") {
		t.Fatal(info)
	}
	r.ChatID = -100
	for _, row := range seriesKeyboard(r, groups, 0, 0, "ExampleBot", cfg, false) {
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
