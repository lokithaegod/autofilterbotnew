package mongo

import (
	"context"
	"errors"
	"time"

	"go.mongodb.org/mongo-driver/bson"
	"go.mongodb.org/mongo-driver/mongo"
	"go.mongodb.org/mongo-driver/mongo/options"
)

type PremiumReminder struct {
	User   int64     `bson:"_id"`
	Expiry time.Time `bson:"expires_at"`
}

// The expiry window and the last claimed slot are checked in the same
// write. Restarting the worker or running a second instance cannot resend it.
func (c *Client) ClaimPremiumReminder(ctx context.Context, from, to, slot time.Time) (PremiumReminder, error) {
	var item PremiumReminder
	filter := bson.M{"expires_at": bson.M{"$gte": from, "$lt": to}, "$or": bson.A{
		bson.M{"reminded_slot": bson.M{"$exists": false}}, bson.M{"reminded_slot": bson.M{"$lt": slot}},
	}}
	err := c.db.Collection("PremiumMemberships").FindOneAndUpdate(ctx, filter, bson.M{"$set": bson.M{"reminded_slot": slot}},
		options.FindOneAndUpdate().SetProjection(bson.M{"expires_at": 1})).Decode(&item)
	if errors.Is(err, mongo.ErrNoDocuments) {
		return PremiumReminder{}, nil
	}
	return item, err
}

func (c *Client) ReleasePremiumReminder(ctx context.Context, item PremiumReminder, slot time.Time) error {
	_, err := c.db.Collection("PremiumMemberships").UpdateOne(ctx, bson.M{"_id": item.User, "expires_at": item.Expiry, "reminded_slot": slot}, bson.M{"$unset": bson.M{"reminded_slot": ""}})
	return err
}
