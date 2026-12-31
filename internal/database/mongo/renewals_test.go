package mongo

import (
	"context"
	"os"
	"testing"
	"time"

	"go.mongodb.org/mongo-driver/bson"
	"go.mongodb.org/mongo-driver/bson/primitive"
	"go.mongodb.org/mongo-driver/mongo"
	"go.mongodb.org/mongo-driver/mongo/options"
)

// Run only against a fresh disposable single-node local replica set.
func TestRenewalStore(t *testing.T) {
	if os.Getenv("RENEWAL_LOCAL_TEST") != "1" {
		t.Skip("requires local disposable replica set")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 35*time.Second)
	defer cancel()
	client, err := mongo.Connect(ctx, options.Client().ApplyURI("mongodb://127.0.0.1:27193/?directConnection=true"))
	if err != nil {
		t.Fatal(err)
	}
	defer client.Disconnect(ctx)
	config := bson.M{"_id": "testRenewals", "members": bson.A{bson.M{"_id": 0, "host": "127.0.0.1:27193"}}}
	if e := client.Database("admin").RunCommand(ctx, bson.M{"replSetInitiate": config}).Err(); e != nil {
		t.Fatal(e)
	}
	for {
		var res struct {
			Primary bool `bson:"isWritablePrimary"`
		}
		if e := client.Database("admin").RunCommand(ctx, bson.M{"hello": 1}).Decode(&res); e != nil {
			t.Fatal(e)
		}
		if res.Primary {
			break
		}
		time.Sleep(100 * time.Millisecond)
	}
	db := &Client{db: client.Database("test_renew_" + primitive.NewObjectID().Hex()), client: client}
	defer db.db.Drop(ctx)
	if e := db.EnsureRenewalIndex(ctx); e != nil {
		t.Fatal(e)
	}
	slot := time.Date(2026, 12, 27, 3, 30, 0, 0, time.UTC)
	members := db.db.Collection("PremiumMemberships")
	for i, d := range []time.Duration{0, 72 * time.Hour, 73 * time.Hour} {
		if _, e := members.InsertOne(ctx, bson.M{"_id": int64(i + 1), "expires_at": slot.Add(d)}); e != nil {
			t.Fatal(e)
		}
	}
	claim := func(at time.Time, want int64) {
		t.Helper()
		got, e := db.ClaimRenewal(ctx, at, at.Add(time.Minute))
		if e != nil || got.UserID != want {
			t.Fatalf("claim %+v, want %d, err %v", got, want, e)
		}
	}
	claim(slot, 2)
	claim(slot, 0)
	if _, e := members.DeleteOne(ctx, bson.M{"_id": 3}); e != nil {
		t.Fatal(e)
	}
	for _, h := range []int{9, 24, 33, 48, 57} {
		at := slot.Add(time.Duration(h) * time.Hour)
		claim(at, 2)
		claim(at, 0)
	}
	claim(slot.Add(72*time.Hour), 0)
	expiry := slot.Add(72 * time.Hour)
	for i, d := range []int{30, 60, 90, 200, 0} {
		ref := string(rune('A' + i))
		if ok, e := db.SubmitPremiumRequest(ctx, 2, ref, "tester"); e != nil || !ok {
			t.Fatal(e)
		}
		review, e := db.PendingPayment(ctx, ref)
		if e != nil || review.User != 2 || !review.Previous.Equal(expiry) {
			t.Fatal(review, e)
		}
		review.Admin = 42
		if d > 0 {
			review.Paise = 3000
			stale := review
			stale.Previous = time.Time{}
			if _, _, _, e = db.ResolvePremiumRequest(ctx, ref, d, slot, stale); e == nil {
				t.Fatal("accepted stale preview")
			}
		}
		id, got, _, e := db.ResolvePremiumRequest(ctx, ref, d, slot, review)
		expiry = expiry.Add(time.Duration(d) * 24 * time.Hour)
		if e != nil || id != 2 || d > 0 && !got.Equal(expiry) {
			t.Fatalf("grant %d %v %v", d, got, e)
		}
		if id, _, _, e = db.ResolvePremiumRequest(ctx, ref, d, slot, review); e != nil || id != 0 {
			t.Fatal("duplicate approval", e)
		}
		actual, e := db.PremiumExpiry(ctx, 2)
		if e != nil || !actual.Equal(expiry) {
			t.Fatal(actual, expiry, e)
		}
	}
	claim(slot.Add(81*time.Hour), 0)
	if _, _, _, e := db.ResolvePremiumRequest(ctx, "bad", 500, slot, PaymentReview{}); e == nil {
		t.Fatal("accepted invalid term")
	}

	if err := db.EnsureRevenueIndex(ctx); err != nil {
		t.Fatal(err)
	}
	for _, status := range []string{"approved", "declined", "pending"} {
		row := bson.M{"status": status, "resolved_at": slot, "user_id": 2}
		if status != "approved" {
			row["approved_amount_paise"] = 5000
		}
		if _, e := db.db.Collection("PremiumRequests").InsertOne(ctx, row); e != nil {
			t.Fatal(e)
		}
	}
	var rows []PaidReceipt
	if err := db.WalkPayments(ctx, func(p PaidReceipt) { rows = append(rows, p) }); err != nil || len(rows) != 4 || rows[0].Username != "tester" {
		t.Fatal(err, rows)
	}
	totals, e := db.ApprovalTotals(ctx, 2, slot, slot)
	if e != nil || totals != (PaidTotals{12000, 12000, 12000}) {
		t.Fatal(totals, e)
	}
	for _, want := range []bool{true, false} {
		if ok, e := db.ClaimRevenueReport(ctx, 99, "202612"); e != nil || ok != want {
			t.Fatal(ok, e)
		}
	}

	legacy, err := db.PendingReceipts(ctx, 0)
	if err != nil || len(legacy) != 1 || !IsReviewToken(legacy[0].Token()) {
		t.Fatal(legacy, err)
	}
	if id, _, _, e := db.ResolvePremiumRequest(ctx, legacy[0].Token(), 0, slot, PaymentReview{Admin: 42}); e != nil || id != 2 {
		t.Fatal("legacy rejection", id, e)
	}
	for i, ref := range []string{"123456789012", "photo_1234567890abcdef12345678"} {
		user := int64(901 + i)
		ok, err := db.SubmitPremiumRequest(ctx, user, ref, "payer")
		if !ok || err != nil {
			t.Fatal(err)
		}
		rows, err := db.PendingReceipts(ctx, 0)
		if err != nil || len(rows) != 1 || rows[0].File != "" || rows[0].User != user {
			t.Fatal(rows, err)
		}
		token := rows[0].Token()
		if !IsReviewToken(token) || paymentKey(token) != premiumCodeHash(ref) {
			t.Fatal("invalid key")
		}
		for _, file := range []string{"proof", "replacement"} {
			if ok, e := db.SubmitPremiumReceipt(ctx, user, ref, "payer", file, i == 1); !ok || e != nil {
				t.Fatal(e)
			}
		}
		row, e := db.ReceiptByToken(ctx, token)
		if e != nil || row.File != "proof" || row.Document != (i == 1) {
			t.Fatal(row, e)
		}
		review, e := db.PendingPayment(ctx, token)
		if e != nil || review.User != user {
			t.Fatal(review, e)
		}
		review.Admin = 42
		days := 0
		if i == 1 {
			days = 60
			review.Paise = 3000
		}
		if id, _, _, err := db.ResolvePremiumRequest(ctx, token, days, slot, review); err != nil || id != user {
			t.Fatal(id, err)
		}
		if id, _, _, err := db.ResolvePremiumRequest(ctx, ref, days, slot, review); err != nil || id != 0 {
			t.Fatal("duplicate", id, err)
		}
		if r, e := db.ReceiptByToken(ctx, token); e != nil || r.User != 0 {
			t.Fatal("stale", e)
		}
		if n, e := db.db.Collection("PremiumRequests").CountDocuments(ctx, bson.M{"receipt_file": bson.M{"$exists": true}}); e != nil || n != 0 {
			t.Fatal("receipt retained", e)
		}
	}
}
