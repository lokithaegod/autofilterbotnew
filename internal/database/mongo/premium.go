package mongo

import (
	"context"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"errors"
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

// SubmitPremiumRequest reserves a payment reference for one subscriber.
func (c *Client) SubmitPremiumRequest(ctx context.Context, userID int64, reference string) (bool, error) {
	filter := bson.M{"_id": premiumCodeHash(reference), "user_id": userID, "status": "pending"}
	_, err := c.db.Collection("PremiumRequests").UpdateOne(ctx, filter,
		bson.M{"$setOnInsert": bson.M{"created_at": time.Now()}}, options.Update().SetUpsert(true))
	if mongo.IsDuplicateKeyError(err) {
		return false, nil
	}
	return err == nil, err
}

// ResolvePremiumRequest finalizes a request exactly once. Approval and the
// membership extension commit together.
func (c *Client) ResolvePremiumRequest(ctx context.Context, reference string, approve bool, now time.Time) (int64, time.Time, error) {
	session, err := c.client.StartSession()
	if err != nil {
		return 0, time.Time{}, err
	}
	defer session.EndSession(ctx)
	type resolution struct {
		UserID int64 `bson:"user_id"`
		Expiry time.Time
	}
	result, err := session.WithTransaction(ctx, func(sc mongo.SessionContext) (any, error) {
		var resolved resolution
		status := "declined"
		if approve {
			status = "approved"
		}
		err := c.db.Collection("PremiumRequests").FindOneAndUpdate(sc,
			bson.M{"_id": premiumCodeHash(reference), "status": "pending"},
			bson.M{"$set": bson.M{"status": status, "resolved_at": now}}).Decode(&resolved)
		if errors.Is(err, mongo.ErrNoDocuments) {
			return resolution{}, nil
		}
		if err != nil || !approve {
			return resolved, err
		}
		var membership struct {
			ExpiresAt time.Time `bson:"expires_at"`
		}
		base := bson.M{"$max": bson.A{now, "$expires_at"}}
		update := mongo.Pipeline{
			{{Key: "$set", Value: bson.M{"expires_at": bson.M{"$add": bson.A{base, premiumDuration.Milliseconds()}}}}},
		}
		err = c.db.Collection("PremiumMemberships").FindOneAndUpdate(sc, bson.M{"_id": resolved.UserID},
			update, options.FindOneAndUpdate().SetUpsert(true).SetReturnDocument(options.After)).Decode(&membership)
		resolved.Expiry = membership.ExpiresAt
		return resolved, err
	})
	if err != nil {
		return 0, time.Time{}, err
	}
	resolved := result.(resolution)
	return resolved.UserID, resolved.Expiry, nil
}

func (c *Client) TrackPremiumAdmission(ctx context.Context, userID int64, now time.Time) (bool, error) {
	result, err := c.db.Collection("PremiumMemberships").UpdateOne(ctx,
		bson.M{"_id": userID, "expires_at": bson.M{"$gt": now}},
		bson.M{"$set": bson.M{"channel_admission": true}})
	return err == nil && result.MatchedCount == 1, err
}

func (c *Client) ExpiredPremiumAdmissions(ctx context.Context, now time.Time) ([]int64, error) {
	cursor, err := c.db.Collection("PremiumMemberships").Find(ctx,
		bson.M{"channel_admission": true, "expires_at": bson.M{"$lte": now}},
		options.Find().SetLimit(50).SetProjection(bson.M{"_id": 1}))
	if err != nil {
		return nil, err
	}
	var rows []struct {
		ID int64 `bson:"_id"`
	}
	if err := cursor.All(ctx, &rows); err != nil {
		return nil, err
	}
	ids := make([]int64, 0, len(rows))
	for _, row := range rows {
		ids = append(ids, row.ID)
	}
	return ids, nil
}

func (c *Client) ClearExpiredPremiumAdmission(ctx context.Context, userID int64, now time.Time) error {
	_, err := c.db.Collection("PremiumMemberships").UpdateOne(ctx,
		bson.M{"_id": userID, "expires_at": bson.M{"$lte": now}},
		bson.M{"$unset": bson.M{"channel_admission": ""}})
	return err
}
