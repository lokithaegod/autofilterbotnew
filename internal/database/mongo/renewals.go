package mongo

import (
	"context"
	"errors"
	"time"

	"go.mongodb.org/mongo-driver/bson"
	"go.mongodb.org/mongo-driver/mongo"
	"go.mongodb.org/mongo-driver/mongo/options"
)

type RenewalMember struct {
	UserID int64     `bson:"_id"`
	Expiry time.Time `bson:"expires_at"`
}

func (c *Client) EnsureRenewalIndex(ctx context.Context) error {
	_, err := c.db.Collection("PremiumMemberships").Indexes().CreateOne(ctx, mongo.IndexModel{Keys: bson.D{{Key: "expires_at", Value: 1}}})
	return err
}

// Claim one reminder on the membership itself. A concurrent renewal moves
// expires_at outside this window. Restarts and overlapping workers share the slot.
func (c *Client) ClaimRenewal(ctx context.Context, slot, now time.Time) (RenewalMember, error) {
	var member RenewalMember
	filter := bson.M{
		"_id":        bson.M{"$gt": 0},
		"expires_at": bson.M{"$gt": now, "$lte": slot.Add(72 * time.Hour)},
		"$or":        bson.A{bson.M{"renewal_slot": bson.M{"$exists": false}}, bson.M{"renewal_slot": bson.M{"$lt": slot}}},
	}
	err := c.db.Collection("PremiumMemberships").FindOneAndUpdate(ctx, filter, bson.M{"$set": bson.M{"renewal_slot": slot}}, options.FindOneAndUpdate().SetSort(bson.D{{Key: "expires_at", Value: 1}})).Decode(&member)
	if errors.Is(err, mongo.ErrNoDocuments) {
		return RenewalMember{}, nil
	}
	return member, err
}

// Only release a claim when Telegram explicitly rejected the send for rate limiting.
func (c *Client) ReleaseRenewal(ctx context.Context, m RenewalMember, slot time.Time) error {
	_, err := c.db.Collection("PremiumMemberships").UpdateOne(ctx, bson.M{"_id": m.UserID, "expires_at": m.Expiry, "renewal_slot": slot}, bson.M{"$unset": bson.M{"renewal_slot": ""}})
	return err
}
