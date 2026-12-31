package mongo

import (
	"context"
	"fmt"
	"go.mongodb.org/mongo-driver/bson"
	"go.mongodb.org/mongo-driver/mongo"
	"go.mongodb.org/mongo-driver/mongo/options"
	"time"
)

// Retain only update IDs across retries and overlapping deploys.
func (c *Client) InitWebhook(ctx context.Context) error {
	_, err := c.db.Collection("TelegramUpdateReceipts").Indexes().CreateOne(ctx, mongo.IndexModel{Keys: bson.D{{Key: "at", Value: 1}}, Options: options.Index().SetExpireAfterSeconds(172800)})
	return err
}
func (c *Client) ClaimWebhook(ctx context.Context, bot, update int64) (bool, error) {
	_, err := c.db.Collection("TelegramUpdateReceipts").InsertOne(ctx, bson.M{"_id": fmt.Sprintf("%d/%d", bot, update), "at": time.Now()})
	if mongo.IsDuplicateKeyError(err) {
		return false, nil
	}
	return err == nil, err
}

// Atomically advance the last successful probe and return the prior heartbeat.
func (c *Client) WebhookHeartbeat(ctx context.Context, bot int64, now time.Time) (time.Time, error) {
	var prev struct{ At time.Time }
	err := c.db.Collection("TelegramHeartbeat").FindOneAndUpdate(ctx, bson.M{"_id": bot}, bson.M{"$max": bson.M{"at": now}}, options.FindOneAndUpdate().SetUpsert(true)).Decode(&prev)
	if err == mongo.ErrNoDocuments {
		return time.Time{}, nil
	}
	return prev.At, err
}
