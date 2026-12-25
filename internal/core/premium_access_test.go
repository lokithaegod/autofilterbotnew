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
