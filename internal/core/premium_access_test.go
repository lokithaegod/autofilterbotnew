package core

import (
	"testing"

	"github.com/Jisin0/autofilterbot/internal/autofilter"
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
