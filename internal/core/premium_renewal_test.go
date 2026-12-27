package core

import (
	"context"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/Jisin0/autofilterbot/internal/app"
	"github.com/Jisin0/autofilterbot/internal/database/mongo"
	"github.com/PaulSonOfLars/gotgbot/v2"
	"go.mongodb.org/mongo-driver/bson/primitive"
	"go.uber.org/zap"
)

func TestPremiumPlans(t *testing.T) {
	ref := "photo_" + strings.Repeat("a", 24)
	buttons := premiumReviewButtons(ref, 7, "").InlineKeyboard
	for i, want := range []int{3, 6, 12, 0} {
		data := buttons[i][0].CallbackData
		parts := strings.Split(data, "|")
		p, ok := planForAction(parts[1])
		if !ok || p.months != want || parts[2] != ref || len(data) > 64 {
			t.Fatal(data, p)
		}
		if want != 0 {
			amount := []int{30, 50, 100}[i]
			b := donationPlanRows()[i][0]
			if !strings.HasSuffix(b.Url, fmt.Sprintf("&amount=%d", amount)) || !strings.Contains(b.Text, p.label) || !strings.Contains(premiumOffers, p.label) {
				t.Fatal(b)
			}
		}
	}
	for _, bad := range []string{"decline", "plan1", "plan999", "approve12"} {
		if _, ok := planForAction(bad); ok {
			t.Fatal(bad)
		}
	}
}

func TestReminderWindowsIST(t *testing.T) {
	for hour, want := range map[int]int{8: 0, 9: 9, 11: 9, 12: 0, 17: 0, 18: 18, 20: 18, 21: 0} {
		now := time.Date(2027, 1, 2, hour, 0, 0, 0, availabilityIST)
		got := premiumReminderSlot(now.UTC())
		if (want == 0) != got.IsZero() || want != 0 && got.Hour() != want {
			t.Fatal(now, got)
		}
	}
}

func TestPremiumRenewalMongo(t *testing.T) {
	if os.Getenv("PREMIUM_TEST_MONGO") != "1" {
		t.Skip("requires isolated local Mongo replica set on 27190")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 35*time.Second)
	defer cancel()
	db, err := mongo.NewClient(ctx, "mongodb://127.0.0.1:27190/?replicaSet=test", zap.NewNop(), mongo.NewClientOpts{DatabaseName: "test_premium_" + primitive.NewObjectID().Hex()})
	if err != nil {
		t.Fatal(err)
	}
	defer db.Shutdown()
	prev := _app
	_app = &Core{App: app.App{DB: db, Log: zap.NewNop()}, Ctx: ctx}
	defer func() { _app = prev }()
	date := func(year int, m time.Month, d int) time.Time {
		return time.Date(year, m, d, 0, 15, 0, 0, availabilityIST)
	}
	grant := func(ref string, months int, now, start, expiry time.Time) {
		if ok, e := db.SubmitPremiumRequest(ctx, 7, ref); !ok || e != nil {
			t.Fatal(ok, e)
		}
		id, end, _, e := db.ResolvePremiumRequest(ctx, ref, true, months, now)
		if e != nil || id != 7 || !end.Equal(expiry) {
			t.Fatal(id, end, expiry, e)
		}
		if id, _, _, e := db.ResolvePremiumRequest(ctx, ref, true, months, now); e != nil || id != 0 {
			t.Fatal("duplicate approval", e)
		}
		s, x, e := db.PremiumTerm(ctx, 7)
		if e != nil || !s.Equal(start) || !x.Equal(expiry) {
			t.Fatal(s, x, e)
		}
	}
	jan := date(2027, 1, 31)
	apr := date(2027, 4, 30)
	grant("first", 3, jan, jan, apr)
	var sent atomic.Int32
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.FormValue("chat_id") != "7" || !strings.Contains(r.FormValue("reply_markup"), "cmd:donate") || !strings.Contains(r.FormValue("text"), premiumExpiryText(apr)) {
			t.Error("wrong reminder")
		}
		sent.Add(1)
		fmt.Fprint(w, `{"ok":true,"result":{"message_id":1,"date":1,"chat":{"id":7,"type":"private"}}}`)
	}))
	defer server.Close()
	bot, err := gotgbot.NewBot("123:test", &gotgbot.BotOpts{DisableTokenCheck: true, BotClient: &gotgbot.BaseBotClient{DefaultRequestOpts: &gotgbot.RequestOpts{APIURL: server.URL}}})
	if err != nil {
		t.Fatal(err)
	}
	check := func(day, hour int) {
		slot := requestDay(apr).AddDate(0, 0, -day).Add(time.Duration(hour) * time.Hour)
		for range 2 {
			if _, e := sendPremiumReminders(ctx, bot, slot, func() time.Time { return slot }); e != nil {
				t.Fatal(e)
			}
		}
	}
	for d := 4; d >= 1; d-- {
		check(d, 9)
		check(d, 18)
	}
	if sent.Load() != 6 {
		t.Fatal(sent.Load())
	}
	oct := date(2027, 10, 30)
	grant("renew", 6, apr.Add(-time.Hour), apr, oct)
	check(0, 9)
	if sent.Load() != 6 {
		t.Fatal("unexpected notice after renewal")
	}
	leap := date(2028, 2, 29)
	end := date(2029, 2, 28)
	grant("leap", 12, leap, leap, end)
	grant("custom", 0, end.Add(-48*time.Hour), end, end.Add(30*24*time.Hour))
	slot := requestDay(end).AddDate(0, 0, -1).Add(18 * time.Hour)
	if _, e := sendPremiumReminders(ctx, bot, slot, func() time.Time { return slot }); e != nil || sent.Load() != 6 {
		t.Fatal("old expiry triggered after renewal", e)
	}
	if ok, e := db.SubmitPremiumRequest(ctx, 7, "declined"); !ok || e != nil {
		t.Fatal(e)
	}
	if _, _, _, e := db.ResolvePremiumRequest(ctx, "declined", false, 0, end); e != nil {
		t.Fatal(e)
	}
	if expiry, e := db.PremiumExpiry(ctx, 7); e != nil || !expiry.Equal(end.Add(30*24*time.Hour)) {
		t.Fatal("decline changed membership", expiry, e)
	}
}
