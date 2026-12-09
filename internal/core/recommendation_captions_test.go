package core

import (
	"strings"
	"testing"
)

func TestRecommendationCaption(t *testing.T) {
	base := "𝐌𝐨𝐯𝐢𝐞𝐬 𝐍𝐚𝐦𝐞 : Pride & Prejudice (2005)\nLanguage : English\nGenre : Drama\nMalayalam Sub: Available ✅\n@cbmoviesbot"
	for _, tc := range []struct {
		line string
		want bool
	}{
		{"", false},
		{"\n𝐓𝐚𝐦𝐢𝐥 𝐃𝐮𝐛𝐛: ✅", true},
		{"\nTamil Dubb: Not available 🚫", false},
	} {
		out, ok := recommendationCaption(base + tc.line)
		if !ok || !strings.Contains(out, "Pride &amp; Prejudice") || !strings.HasSuffix(out, recommendationInstructions) {
			t.Fatalf("unexpected rewritten caption: %s", out)
		}
		if strings.Contains(out, "Tamil Dubb:") != tc.want {
			t.Fatalf("unexpected Tamil Dubb line for %q: %s", tc.line, out)
		}
	}
}

func TestLegacyRecommendationCaptionWithoutGenre(t *testing.T) {
	for _, handle := range []string{"@Cine_Buddybot", "@CineBuddy1Bot"} {
		out, ok := recommendationCaption("Movie Name : Lucy 2014\nLanguage : English\nMalayalam sub: Available ✅\n" + handle)
		if !ok || !strings.Contains(out, "Lucy 2014") || strings.Contains(out, "Genre") || strings.Contains(out, handle) {
			t.Fatalf("unexpected caption for %s: %s", handle, out)
		}
	}
}
