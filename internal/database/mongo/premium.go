package mongo

import (
	"context"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base32"
	"encoding/hex"
	"errors"
	"strings"
	"time"

	"go.mongodb.org/mongo-driver/bson"
	"go.mongodb.org/mongo-driver/mongo"
	"go.mongodb.org/mongo-driver/mongo/options"
)

const premiumDuration = 30 * 24 * time.Hour

func premiumCodeHash(code string) string {
	digest := sha256.Sum256([]byte(code))
	return hex.EncodeToString(digest[:])
}

func (c *Client) IssuePremiumCode(ctx context.Context, userID int64) (string, error) {
	var bytes [16]byte
	if _, err := rand.Read(bytes[:]); err != nil {
		return "", err
	}
	code := hex.EncodeToString(bytes[:])
	_, err := c.db.Collection("PremiumMemberships").UpdateOne(ctx, bson.M{"_id": userID},
		bson.M{"$set": bson.M{"pending_hash": premiumCodeHash(code)}}, options.Update().SetUpsert(true))
	if err != nil {
		return "", err
	}
	return code, nil
}

// RedeemPremiumCode consumes the pending code and grants access in a single
// write. A renewal extends existing access or starts a new term after expiry.
func (c *Client) RedeemPremiumCode(ctx context.Context, userID int64, code string, now time.Time) (time.Time, error) {
	var result struct {
		ExpiresAt time.Time `bson:"expires_at"`
	}
	filter := bson.M{"_id": userID, "pending_hash": premiumCodeHash(code)}
	base := bson.M{"$max": bson.A{now, "$expires_at"}}
	update := mongo.Pipeline{
		{{Key: "$set", Value: bson.M{"expires_at": bson.M{"$add": bson.A{base, premiumDuration.Milliseconds()}}}}},
		{{Key: "$unset", Value: "pending_hash"}},
	}
	err := c.db.Collection("PremiumMemberships").FindOneAndUpdate(ctx, filter, update,
		options.FindOneAndUpdate().SetReturnDocument(options.After)).Decode(&result)
	if errors.Is(err, mongo.ErrNoDocuments) {
		return time.Time{}, nil
	}
	return result.ExpiresAt, err
}

func (c *Client) PremiumExpiry(ctx context.Context, userID int64) (time.Time, error) {
	var result struct {
		ExpiresAt time.Time `bson:"expires_at"`
	}
	err := c.db.Collection("PremiumMemberships").FindOne(ctx, bson.M{"_id": userID}).Decode(&result)
	if errors.Is(err, mongo.ErrNoDocuments) {
		return time.Time{}, nil
	}
	return result.ExpiresAt, err
}

func (c *Client) SavePremiumFileSelection(ctx context.Context, userID int64, payload string) error {
	_, err := c.db.Collection("PremiumFileSelections").UpdateOne(ctx, bson.M{"_id": userID},
		bson.M{"$set": bson.M{"payload": payload}}, options.Update().SetUpsert(true))
	return err
}

// SubmitPremiumRequest reserves a payment reference for one subscriber.
func (c *Client) SubmitPremiumRequest(ctx context.Context, userID int64, reference, username string) (bool, error) {
	return c.SubmitPremiumReceipt(ctx, userID, reference, username, "", false)
}
func (c *Client) SubmitPremiumReceipt(ctx context.Context, userID int64, reference, username, file string, document bool) (bool, error) {
	var selection struct{ Payload string }
	err := c.db.Collection("PremiumFileSelections").FindOne(ctx, bson.M{"_id": userID}).Decode(&selection)
	if err != nil && !errors.Is(err, mongo.ErrNoDocuments) {
		return false, err
	}
	filter := bson.M{"_id": premiumCodeHash(reference), "user_id": userID, "status": "pending"}
	initial := bson.M{"created_at": time.Now(), "payload": selection.Payload, "payer_username": username}
	if file != "" {
		initial["receipt_file"] = file
		initial["receipt_document"] = document
	}
	result, err := c.db.Collection("PremiumRequests").UpdateOne(ctx, filter, bson.M{"$setOnInsert": initial}, options.Update().SetUpsert(true))
	if err == nil && file != "" && result.MatchedCount > 0 {
		// Allow a screenshot to supplement a text reference, never replace evidence.
		filter["receipt_file"] = bson.M{"$exists": false}
		_, err = c.db.Collection("PremiumRequests").UpdateOne(ctx, filter, bson.M{"$set": bson.M{"receipt_file": file, "receipt_document": document}})
	}
	if mongo.IsDuplicateKeyError(err) {
		return false, nil
	}
	return err == nil, err
}

type PaymentReview struct {
	Admin, User, Paise int64
	Previous           time.Time
}

func (c *Client) PendingPayment(ctx context.Context, ref string) (PaymentReview, error) {
	var row struct {
		User int64 `bson:"user_id"`
	}
	err := c.db.Collection("PremiumRequests").FindOne(ctx, bson.M{"_id": paymentKey(ref), "status": "pending"}).Decode(&row)
	if errors.Is(err, mongo.ErrNoDocuments) {
		return PaymentReview{}, nil
	}
	if err != nil {
		return PaymentReview{}, err
	}
	previous, err := c.PremiumExpiry(ctx, row.User)
	return PaymentReview{User: row.User, Previous: previous}, err
}

// ResolvePremiumRequest finalizes a request exactly once. Approval and the
// membership extension commit together.
func (c *Client) ResolvePremiumRequest(ctx context.Context, reference string, days int, now time.Time, review PaymentReview) (int64, time.Time, string, error) {
	switch days {
	case 0, 30, 60, 90, 200:
	default:
		return 0, time.Time{}, "", errors.New("unsupported premium term")
	}
	approve := days > 0
	if review.Admin <= 0 || (approve && (review.Paise < 100 || review.User <= 0)) {
		return 0, time.Time{}, "", errors.New("missing verified payment")
	}
	session, err := c.client.StartSession()
	if err != nil {
		return 0, time.Time{}, "", err
	}
	defer session.EndSession(ctx)
	type resolution struct {
		UserID  int64 `bson:"user_id"`
		Expiry  time.Time
		Payload string
	}
	result, err := session.WithTransaction(ctx, func(sc mongo.SessionContext) (any, error) {
		var resolved resolution
		status := "declined"
		if approve {
			status = "approved"
		}
		err := c.db.Collection("PremiumRequests").FindOneAndUpdate(sc,
			bson.M{"_id": paymentKey(reference), "status": "pending"},
			bson.M{"$unset": bson.M{"receipt_file": "", "receipt_document": ""}, "$set": bson.M{"status": status, "resolved_at": now, "granted_days": days, "reviewed_by": review.Admin, "approved_amount_paise": review.Paise}}).Decode(&resolved)
		if errors.Is(err, mongo.ErrNoDocuments) {
			return resolution{}, nil
		}
		if err != nil || !approve {
			return resolved, err
		}
		previous, err := c.PremiumExpiry(sc, resolved.UserID)
		if err != nil {
			return resolved, err
		}
		if resolved.UserID != review.User || !previous.Equal(review.Previous) {
			return resolved, errors.New("membership changed since preview")
		}
		expiry, err := c.extendPremiumMembership(sc, resolved.UserID, now, time.Duration(days)*24*time.Hour)
		resolved.Expiry = expiry
		return resolved, err
	})
	if err != nil {
		return 0, time.Time{}, "", err
	}
	resolved := result.(resolution)
	return resolved.UserID, resolved.Expiry, resolved.Payload, nil
}

func (c *Client) extendPremiumMembership(ctx context.Context, userID int64, now time.Time, duration time.Duration) (time.Time, error) {
	var membership struct {
		ExpiresAt time.Time `bson:"expires_at"`
	}
	base := bson.M{"$max": bson.A{now, "$expires_at"}}
	update := mongo.Pipeline{
		{{Key: "$set", Value: bson.M{"expires_at": bson.M{"$add": bson.A{base, duration.Milliseconds()}}}}},
	}
	err := c.db.Collection("PremiumMemberships").FindOneAndUpdate(ctx, bson.M{"_id": userID},
		update, options.FindOneAndUpdate().SetUpsert(true).SetReturnDocument(options.After)).Decode(&membership)
	return membership.ExpiresAt, err
}

func newShareablePremiumCode(label string, now time.Time) (string, bson.M, error) {
	var random [8]byte
	if _, err := rand.Read(random[:]); err != nil {
		return "", nil, err
	}
	code := label + "-" + base32.StdEncoding.WithPadding(base32.NoPadding).EncodeToString(random[:])
	return code, bson.M{"_id": premiumCodeHash(strings.ToLower(code)), "issued_at": now}, nil
}

func (c *Client) IssueShareablePremiumCode(ctx context.Context, label string) (string, error) {
	code, doc, err := newShareablePremiumCode(label, time.Now())
	if err != nil {
		return "", err
	}
	_, err = c.db.Collection("PremiumShareableCodes").InsertOne(ctx, doc)
	if err != nil {
		return "", err
	}
	return code, nil
}

// IssueShareablePremiumCodes saves the batch atomically before returning any codes.
func (c *Client) IssueShareablePremiumCodes(ctx context.Context, labels []string) ([]string, error) {
	now := time.Now()
	codes := make([]string, 0, len(labels))
	docs := make([]any, 0, len(labels))
	for _, label := range labels {
		code, doc, err := newShareablePremiumCode(label, now)
		if err != nil {
			return nil, err
		}
		codes = append(codes, code)
		docs = append(docs, doc)
	}

	session, err := c.client.StartSession()
	if err != nil {
		return nil, err
	}
	defer session.EndSession(ctx)
	_, err = session.WithTransaction(ctx, func(sc mongo.SessionContext) (any, error) {
		return c.db.Collection("PremiumShareableCodes").InsertMany(sc, docs)
	})
	if err != nil {
		return nil, err
	}
	return codes, nil
}

// ClaimShareablePremiumCode grants the first claimant access exactly once.
func (c *Client) ClaimShareablePremiumCode(ctx context.Context, userID int64, code string, now time.Time) (time.Time, error) {
	session, err := c.client.StartSession()
	if err != nil {
		return time.Time{}, err
	}
	defer session.EndSession(ctx)
	result, err := session.WithTransaction(ctx, func(sc mongo.SessionContext) (any, error) {
		claim, err := c.db.Collection("PremiumShareableCodes").UpdateOne(sc,
			bson.M{"_id": premiumCodeHash(strings.ToLower(code)), "claimed_by": bson.M{"$exists": false}},
			bson.M{"$set": bson.M{"claimed_by": userID, "claimed_at": now}})
		if err != nil || claim.MatchedCount == 0 {
			return time.Time{}, err
		}
		return c.extendPremiumMembership(sc, userID, now, premiumDuration)
	})
	if err != nil {
		return time.Time{}, err
	}
	return result.(time.Time), nil
}

func (c *Client) BeginDonationReceipt(ctx context.Context, userID int64, now time.Time) error {
	_, err := c.db.Collection("PremiumFileSelections").UpdateOne(ctx, bson.M{"_id": userID},
		bson.M{"$set": bson.M{"receipt_started_at": now}}, options.Update().SetUpsert(true))
	return err
}

func (c *Client) DonationReceiptWindow(ctx context.Context, userID int64, now time.Time) (time.Time, error) {
	var result struct {
		StartedAt time.Time `bson:"receipt_started_at"`
	}
	err := c.db.Collection("PremiumFileSelections").FindOne(ctx, bson.M{
		"_id": userID, "receipt_started_at": bson.M{"$gt": now.Add(-30 * time.Minute)},
	}).Decode(&result)
	if errors.Is(err, mongo.ErrNoDocuments) {
		return time.Time{}, nil
	}
	return result.StartedAt, err
}

func (c *Client) FinishDonationReceipt(ctx context.Context, userID int64, startedAt time.Time) error {
	_, err := c.db.Collection("PremiumFileSelections").UpdateOne(ctx,
		bson.M{"_id": userID, "receipt_started_at": startedAt},
		bson.M{"$unset": bson.M{"receipt_started_at": ""}})
	return err
}
