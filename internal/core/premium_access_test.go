package core

import (
	"strings"
	"testing"

	"github.com/Jisin0/autofilterbot/internal/autofilter"
	"github.com/Jisin0/autofilterbot/internal/config"
)

func TestPremiumSearchPageNavigation(t *testing.T) {
	result := &autofilter.SearchResult{
		UniqueId: "result", PremiumFiles: make([]autofilter.Files, 2),
		Files: make([]autofilter.Files, 2),
	}
	for _, tc := range []struct {
		position int
		want     []string
	}{
		{0, []string{"ignore", "navg|result_-2"}},
		{1, []string{"navg|result_-1", "ignore", "navg|result_0"}},
		{2, []string{"navg|result_-2", "ignore", "navg|result_1"}},
		{3, []string{"navg|result_0", "ignore"}},
	} {
		buttons := premiumAwareFooter(result, tc.position)
		if len(buttons) != len(tc.want) {
			t.Fatalf("page %d got %d buttons, want %d", tc.position, len(buttons), len(tc.want))
		}
		for i, button := range buttons {
			if button.CallbackData != tc.want[i] {
				t.Errorf("page %d button %d got %q, want %q", tc.position, i, button.CallbackData, tc.want[i])
			}
		}
	}
}

func TestLockedPremiumPreviewKeepsSecureDownloadRoute(t *testing.T) {
	result := &autofilter.SearchResult{
		UniqueId:     "result",
		ChatID:       -1001234,
		PremiumFiles: []autofilter.Files{{testDirectFile("premium_example", "Series.S01E02.mkv")}},
	}
	locked := premiumSearchKeyboard(result, 0, "ExampleBot", &config.Config{}, false)
	unlocked := premiumSearchKeyboard(result, 0, "ExampleBot", &config.Config{}, true)
	if !strings.HasPrefix(locked[0][0].Text, "🔒") || !strings.HasPrefix(locked[1][0].Text, "🔒 S01E02") {
		t.Fatalf("expected lock markers on heading and episode: %+v", locked)
	}
	if locked[1][0].Url == "" || locked[1][0].Url != unlocked[1][0].Url {
		t.Fatal("locked previews must route through the same membership-checked download")
	}
}

func TestPremiumEpisodeOrderAndLabels(t *testing.T) {
	first := testDirectFile("one", "The.Mentalist.S01E01.720p.mkv")
	second := testDirectFile("two", "@Cine_budd_y.The.Mentalist.S01E02.720p.mkv")
	second.OriginalFileName = second.FileName
	second.FileSize = 300 << 20
	first.FileSize = 351 << 20
	caption := "Muxed By @Cine_budd_y"
	second.Caption = &caption
	pages := []autofilter.Files{
		{testDirectFile("ten", "Cine budd y The Mentalist S01E10"), second},
		{testDirectFile("next", "The.Mentalist.S02E01.mkv"), first},
	}
	autofilter.SortSearchResults(pages, "Mentalist")
	result := &autofilter.SearchResult{PremiumFiles: pages}
	rows := premiumSearchKeyboard(result, 0, "ExampleBot", &config.Config{}, true)
	for i, want := range []string{"S01E01 · 351.00 MB · The Mentalist", "S01E02 · 300.00 MB · The Mentalist"} {
		if got := rows[i+1][0].Text; got != want {
			t.Errorf("got %q, want %q", got, want)
		}
	}
	if pages[1][0].UniqueId != "ten" || pages[1][1].UniqueId != "next" {
		t.Error("incorrect episode order across pages")
	}
	if got := pages[0][1]; got.FileName != second.FileName || got.OriginalFileName != second.OriginalFileName || got.Caption == nil || *got.Caption != "Muxed By @Cine_budd_y" {
		t.Error("source data changed")
	}
}

func TestPremiumPagesLeadToFreeSeasons(t *testing.T) {
	f := testDirectFile
	r := &autofilter.SearchResult{UniqueId: "result", ChatID: 7, FromUser: 7,
		PremiumFiles: []autofilter.Files{{f("p1", "Show.S01E02.mkv")}, {f("p2", "Show.S03E01.mkv")}, {f("p3", "Show.S04E01.mkv")}},
		Files:        []autofilter.Files{{f("b", "Show.S02E03.mkv")}, {f("a", "Show.S01E01.mkv")}}}
	cfg := &config.Config{}
	for _, unlocked := range []bool{false, true} {
		for page := range r.PremiumFiles {
			rows := premiumSearchKeyboard(r, page, "ExampleBot", cfg, unlocked)
			if len(rows) < 2 || len(rows[1]) != 1 || rows[1][0].Url == "" {
				t.Fatalf("expected one full-width download button on page %d, unlocked=%v", page, unlocked)
			}
			if len(rows) != 4 || !strings.Contains(rows[0][0].Text, "Premium Malayalam") || rows[2][0].Text != "📂 Jump to Free Results" || rows[2][0].CallbackData != "series|result|-1|0" {
				t.Fatal(page, rows)
			}
			next := rows[3][len(rows[3])-1].CallbackData
			if want := []string{"navg|result_-2", "navg|result_-3", "series|result|-1|0"}[page]; next != want {
				t.Fatal(page, next)
			}
		}
	}
	home := seriesKeyboard(r, -1, 0, "ExampleBot", cfg)
	if len(home) != 5 || home[0][0].Text != "Season 01 · 1 episode" || !strings.HasPrefix(home[1][0].Text, "Season 02") || home[3][0].CallbackData != "navg|result_-1" || home[4][0].CallbackData != "navg|result_0" {
		t.Fatal(home)
	}
	if len(freeSeriesGroups(r)) != 2 || len(seriesGroups(r)) != 4 {
		t.Fatal("free menu and alerts must use different inventories")
	}
	r.Files = []autofilter.Files{{f("movie", "Movie.2026.mkv")}}
	rows := premiumSearchKeyboard(r, 2, "ExampleBot", cfg, true)
	if rows[2][0].CallbackData != "navg|result_0" || rows[3][2].CallbackData != "navg|result_0" {
		t.Fatal(rows)
	}
	r.Files = nil
	rows = premiumSearchKeyboard(r, 2, "ExampleBot", cfg, false)
	if len(rows) != 3 || len(rows[2]) != 2 || seriesKeyboard(r, -1, 0, "ExampleBot", cfg) != nil {
		t.Fatal(rows)
	}
}
