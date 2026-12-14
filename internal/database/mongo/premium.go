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
