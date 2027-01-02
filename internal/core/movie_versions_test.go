package core

import (
	"github.com/Jisin0/autofilterbot/internal/autofilter"
	"github.com/Jisin0/autofilterbot/internal/database/mongo"
	"github.com/Jisin0/autofilterbot/internal/model"
	"strings"
	"testing"
)

func TestMovieVersionSpacing(t *testing.T) {
	p := newImportPlan("udta teer", "", "")
	const mb = int64(1 << 20)
	p.index("Udta.Teer.2026.1080p.mkv", 4000*mb)
	for _, d := range []int64{-100 * mb, -100*mb + 1, 0, 100*mb - 1, 100 * mb} {
		if p.closeMovie("2026|size", 4000*mb+d) != (d > -100*mb && d < 100*mb) {
			t.Fatal("gap", d)
		}
	}
	if p.closeMovie("2025|size", 4000*mb) {
		t.Fatal("different release")
	}
	for _, size := range []int64{3700, 3000, 2500, 2200, 2000} {
		if p.closeMovie("2026|size", size*mb) {
			t.Fatal(size)
		}
		p.rememberMovie("2026|size", size*mb)
		if !p.closeMovie("2026|size", (size+95)*mb) {
			t.Fatal("duplicate", size)
		}
	}
	tv := newImportPlan("the mentalist s01e02", "", "")
	tv.index("The.Mentalist.S01E01.mkv", 400*mb)
	if tv.fileKey("The.Mentalist.S01E02.mkv", 400*mb, true) != "s1e2" || tv.fileKey("The.Mentalist.S01E03.mkv", 400*mb, true) != "" {
		t.Fatal("episode scope")
	}
}
func TestMovieVersionRanking(t *testing.T) {
	if !betterMovie("X.4K.mkv", 100, "X.1080p.mkv", 200) || !betterMovie("X.1080p.mkv", 250, "X.1080p.mkv", 200) {
		t.Fatal("rank")
	}
	p := newImportPlan("udta teer", "2026", "")
	picks, _ := p.buttons(resultList("[1 GB] Udta Teer 2026 720p", "[4 GB] Udta Teer 2026 1080p", "[5 GB] Udta Teer 2025 4K"), false, 1)
	if len(picks) != 2 || picks[0].rank != 1080 {
		t.Fatal(picks)
	}
	a := mongo.AvailabilityAlert{Title: "udta teer", Year: "2026", UserID: 99}
	f := &model.File{UniqueId: "top", OriginalFileName: "Udta.Teer.2026.1080p.mkv", FileSize: 4000 << 20}
	_, b := movieReadyMessage(a, f, "TestBot", true)
	if len(b) != 2 || b[0][0].Style != "success" || !strings.Contains(b[0][0].Text, "1080p") || b[1][0].Url != "https://t.me/TestBot?start=search_udta_teer_2026" {
		t.Fatal(b)
	}
	d, e := autofilter.URLDataFromBase64String(strings.TrimPrefix(b[0][0].Url, "https://t.me/TestBot?start="))
	if e != nil || d.ChatId != 99 || d.FileUniqueId != "top" || !d.HasShortener {
		t.Fatal(d, e)
	}
}
