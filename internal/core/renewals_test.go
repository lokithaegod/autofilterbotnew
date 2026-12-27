package core

import (
	"strings"
	"testing"
	"time"
)

func TestRenewalSchedule(t *testing.T) {
	for h := 0; h < 24; h++ {
		for _, minute := range []int{0, 12, 29, 30, 59} {
			local := time.Date(2026, 12, 27, h, minute, 0, 0, availabilityIST)
			slot, ok := renewalSlot(local.UTC())
			if ok != ((h == 9 || h == 18) && minute < 30) || slot.Hour() != h || slot.Minute() != 0 {
				t.Fatal(local, slot, ok)
			}
		}
	}
	now := time.Date(2026, 12, 27, 9, 0, 0, 0, availabilityIST)
	s := renewalText(now.Add(72*time.Hour), now)
	for _, part := range []string{"30 Dec 2026 at 09:00 IST", "₹1", "₹30 → 60", "₹50 → 90", "₹100 → 200"} {
		if !strings.Contains(s, part) {
			t.Error(part)
		}
	}
	if len([]rune(s)) > 800 || renewButton().CallbackData != "cmd:donate" {
		t.Fatal("renewal content")
	}
}

func TestRenewalApprovals(t *testing.T) {
	reference := "photo_123456789012345678901234"
	rows := reviewButtons(reference, 100, "").InlineKeyboard
	for i, want := range []int{30, 60, 90, 200, 0} {
		data := rows[i][0].CallbackData
		p := strings.Split(data, "|")
		if len(data) > 64 || len(p) != 3 || p[2] != reference {
			t.Fatal(data)
		}
		if got, ok := grantDays(p[1]); !ok || got != want {
			t.Fatal(got, want)
		}
	}
	if got, ok := grantDays("approve"); !ok || got != 30 {
		t.Fatal("old approvals")
	}
	for _, action := range []string{"grant999", "grant0", "grant-30", "grant180", ""} {
		if _, ok := grantDays(action); ok {
			t.Fatal(action)
		}
	}
	for i, a := range []string{"30", "50", "100"} {
		if !strings.HasSuffix(offerButtons()[i].Url, "method=razorpay&amount="+a) {
			t.Error(a)
		}
	}
}
