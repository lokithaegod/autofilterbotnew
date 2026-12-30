package core

import (
	"github.com/Jisin0/autofilterbot/internal/database/mongo"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
	"strings"
	"testing"
	"time"
)

func TestImportCutoffIST(t *testing.T) {
	end := time.Date(2026, 12, 31, 15, 30, 0, 0, time.UTC)
	for _, now := range []time.Time{end.Add(-time.Second), end, end.Add(2 * time.Hour)} {
		if !reportCutoff(now).Equal(end) {
			t.Fatal(now)
		}
	}
	if !reportCutoff(end.Add(3 * time.Hour)).Equal(end.Add(24 * time.Hour)) {
		t.Fatal("midnight rollover")
	}
}
func TestImportDashboardPrivate(t *testing.T) {
	old := importOwner.Swap(75)
	defer importOwner.Store(old)
	for _, c := range []gotgbot.Chat{{Id: 75, Type: "group"}, {Id: 25, Type: "private"}} {
		u := &ext.Context{EffectiveChat: &c, EffectiveUser: &gotgbot.User{Id: 75}}
		if err := importDashboard(nil, u); err != nil {
			t.Fatal(err)
		}
	}
}
func TestImportReportPages(t *testing.T) {
	end := reportCutoff(time.Now())
	events := []mongo.ImportEvent{{Title: "show", Kind: "added", Duplicates: 2}, {Kind: "failed"}, {Kind: "unmatched"}}
	for i := 1; i <= 9; i++ {
		events = append(events, mongo.ImportEvent{At: end.Add(-time.Hour), Kind: "episode", Name: strings.Repeat("🟢", 300), Post: int32(i)})
	}
	text, k := reportView(events, end, 0)
	for _, s := range []string{"Checks completed · 3", "Files posted · 9", "skipped · 2", "Failed checks · 1", "No confirmed match · 1", "1/2"} {
		if !strings.Contains(text, s) {
			t.Fatal(text)
		}
	}
	if len(text) > 4096 || k.InlineKeyboard[0][0].Url != "https://t.me/moviesstorebotmg/1" {
		t.Fatal("limit or target", len(text))
	}
	for _, row := range k.InlineKeyboard {
		for _, b := range row {
			if b.Url == "" && (!importActions.MatchString(b.CallbackData) || len(b.CallbackData) > 64) {
				t.Fatal(b)
			}
		}
	}
	text, k = reportView(events, end, 1)
	if !strings.Contains(text, "2/2") || k.InlineKeyboard[0][0].Url != "https://t.me/moviesstorebotmg/8" {
		t.Fatal("pagination")
	}
	text, _ = reportView(nil, end, 3)
	if !strings.Contains(text, "No activity") {
		t.Fatal(text)
	}
}
func TestImportControls(t *testing.T) {
	startImportRun("sample")
	setImportSource(tvProvider)
	importDuplicate("1")
	importDuplicate("1")
	defer startImportRun("")
	if len(currentImport.skipped) != 1 {
		t.Fatal("double counted")
	}
	for _, off := range []bool{true, false} {
		text, k := statusView(nil, mongo.ImportSettings{Paused: off, Muted: off}, 3, time.Now())
		if !strings.Contains(text, "sample via @ProSearchY11Bot") || !strings.Contains(text, "queue · 3") {
			t.Fatal(text)
		}
		r := k.InlineKeyboard[1]
		if (r[0].CallbackData == "imp|resume") != off || (r[1].CallbackData == "imp|unmute") != off {
			t.Fatal(r)
		}
	}
	if runOutcome(1, 0, nil) != "added" || runOutcome(0, 0, nil) != "unmatched" || runOutcome(0, 1, nil) != "existing" || runOutcome(1, 0, noProviderMatch) != "failed" {
		t.Fatal("wrong status")
	}
}

func TestImportMessagesAllowSaving(t *testing.T) {
	_, keys := statusView(nil, mongo.ImportSettings{}, 0, time.Now())
	opts := importMessageOptions(keys)
	if opts.ProtectContent || opts.ReplyMarkup == nil {
		t.Fatal("import dashboard must allow saving and retain controls")
	}
}
