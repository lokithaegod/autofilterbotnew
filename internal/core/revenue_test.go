package core

import (
	"github.com/Jisin0/autofilterbot/internal/app"
	"github.com/Jisin0/autofilterbot/internal/database/mongo"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"github.com/PaulSonOfLars/gotgbot/v2/ext"
	"strings"
	"testing"
	"time"
)

func TestRevenueDashboard(t *testing.T) {
	start := time.Date(2027, 1, 1, 0, 0, 0, 0, availabilityIST)
	now := start.Add(9 * time.Hour)
	if _, ok := reportMonth(now.Add(-time.Second)); ok {
		t.Fatal("too early")
	}
	if month, ok := reportMonth(now); !ok || month.Format(revMonth) != "202612" {
		t.Fatal(month, ok)
	}
	if _, ok := reportMonth(now.AddDate(0, 0, 1)); ok {
		t.Fatal("wrong day")
	}
	for _, view := range []string{"home", "top", "user", "subs", "plans", "months", "tx", "csv", "find"} {
		b := newBook(now, monthStart(now), view, 1)
		for i, r := range []struct {
			user, amount int64
			name         string
		}{{1, 1000, "Test"}, {1, 3050, "Test"}, {2, 5000, "=unsafe"}, {2, 10000, "=unsafe"}} {
			b.add(mongo.PaidReceipt{Time: start.UTC().Add(time.Duration(i-1) * time.Second), User: r.user, Paise: r.amount, Username: r.name, Days: 60})
		}
		if b.unique != 2 || b.first != 1 || b.today != 18050 || b.week != 19050 || b.all != 19050 || b.plans[60].count != 3 || b.people[1].all.sum != 4050 {
			t.Fatal(b.summary())
		}
		if !strings.Contains(b.summary(), "₹60.17") || !strings.Contains(b.summary(), "Repeat payments 2") {
			t.Fatal(b.summary())
		}
		if ids := b.ids("find", "test"); len(ids) != 1 || ids[0] != 1 {
			t.Fatal(ids)
		}
		if b.ids("top", "")[0] != 2 {
			t.Fatal("bad ranking")
		}
		if view == "csv" {
			data, e := b.export()
			if e != nil || strings.Contains(string(data), "=unsafe") || strings.Count(string(data), "\n") != 4 || !strings.Contains(string(data), "30.50") {
				t.Fatal(string(data), e)
			}
			continue
		}
		text, keys := b.render(0, "test", now.Add(time.Hour))
		if text == "" || len(keys.InlineKeyboard) == 0 {
			t.Fatal(view)
		}
		if view == "user" && (!strings.Contains(text, "Active") || len(b.rows) != 2) {
			t.Fatal(text)
		}
		if view == "months" && !strings.Contains(text, "+1705.00%") {
			t.Fatal(text)
		}
		for _, row := range keys.InlineKeyboard {
			for _, btn := range row {
				if btn.Url == "" && (!revenueData.MatchString(btn.CallbackData) || len(btn.CallbackData) > 64) {
					t.Fatal(btn)
				}
			}
		}
	}
}
func TestRevenueGuard(t *testing.T) {
	old := _app
	_app = &Core{App: app.App{Admins: []int64{1}}}
	defer func() { _app = old }()
	bot := &gotgbot.Bot{}
	for _, chat := range []gotgbot.Chat{{Id: 2, Type: "private"}, {Id: 1, Type: "group"}} {
		m := &gotgbot.Message{From: &gotgbot.User{Id: chat.Id}, Chat: chat, Text: "/revenue"}
		for _, update := range []*gotgbot.Update{{Message: m}, {CallbackQuery: &gotgbot.CallbackQuery{From: *m.From, Message: m, Data: "rev|csv|now|0|0"}}} {
			if err := revenueHandler(bot, ext.NewContext(bot, update, nil)); err != nil {
				t.Fatal(err)
			}
		}
	}
}
