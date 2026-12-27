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
	if len(rows) != 3 || rows[0][0].CallbackData != "premium|amount|"+reference || rows[1][0].CallbackData != "premium|decline|"+reference {
		t.Fatal(rows)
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

func TestPaymentReview(t *testing.T) {
	for input, want := range map[string]int{"1": 30, "₹29.99": 30, "30": 60, "49.99": 60, "50": 90, "99.99": 90, "100": 200, "150": 200, "0": 0, ".99": 0, "-30": 0, "30.001": 0, "30e2": 0, "1,00": 0} {
		if _, days := paymentAmount(input); days != want {
			t.Errorf("%s gave %d", input, days)
		}
	}
	d := paymentDraft{nonce: "one", message: 11, until: time.Now().Add(time.Minute)}
	d.review.Paise, d.days = paymentAmount("₹ 50.50")
	d.review.Previous = time.Date(2027, 1, 1, 5, 30, 0, 0, availabilityIST)
	s := d.preview(d.review.Previous.Add(-24 * time.Hour))
	if !strings.Contains(s, "₹50.50") || !strings.Contains(s, "01 Apr 2027 at 05:30 IST") {
		t.Fatal(s)
	}
	const admin int64 = 1234
	paymentDrafts.Store(admin, d)
	defer paymentDrafts.Delete(admin)
	for _, c := range []struct {
		admin, msg int64
		nonce      string
		ok         bool
	}{{1, 11, "one", false}, {admin, 10, "one", false}, {admin, 11, "wrong", false}, {admin, 11, "one", true}, {admin, 11, "one", false}} {
		if _, ok := takePayment(c.admin, c.msg, c.nonce); ok != c.ok {
			t.Fatal(c)
		}
	}
	d.until = time.Now().Add(-time.Minute)
	paymentDrafts.Store(admin, d)
	if _, ok := takePayment(admin, 11, "one"); ok {
		t.Fatal("accepted expired preview")
	}
}
