package mongo

import (
	"context"
	"errors"
	"time"

	"go.mongodb.org/mongo-driver/bson"
	"go.mongodb.org/mongo-driver/mongo"
	"go.mongodb.org/mongo-driver/mongo/options"
)

// AccountForwardProgress is the last confirmed position for an account copy.
type AccountForwardProgress struct {
	Last     int64     `bson:"last"`
	Copied   int64     `bson:"copied"`
	NextSend time.Time `bson:"next_send,omitempty"`
}

func (c *Client) AccountForwardCheckpoint(ctx context.Context, key string) (AccountForwardProgress, error) {
	var progress AccountForwardProgress
	err := c.db.Collection("AccountForwardProgress").FindOne(ctx, bson.M{"_id": key}).Decode(&progress)
	if errors.Is(err, mongo.ErrNoDocuments) {
		return progress, nil
	}
	return progress, err
}

func (c *Client) SaveAccountForwardCheckpoint(ctx context.Context, key string, progress AccountForwardProgress) error {
	_, err := c.db.Collection("AccountForwardProgress").UpdateOne(ctx, bson.M{"_id": key},
		bson.M{"$max": bson.M{"last": progress.Last, "copied": progress.Copied, "next_send": progress.NextSend}}, options.Update().SetUpsert(true))
	return err
}

func (c *Client) AccountForwardWait(ctx context.Context, owner int64) (time.Time, error) {
	var status struct {
		Until time.Time `bson:"until"`
	}
	err := c.db.Collection("AccountForwardWaits").FindOne(ctx, bson.M{"_id": owner}).Decode(&status)
	if errors.Is(err, mongo.ErrNoDocuments) {
		return time.Time{}, nil
	}
	return status.Until, err
}

func (c *Client) SaveAccountForwardWait(ctx context.Context, owner int64, until time.Time) error {
	_, err := c.db.Collection("AccountForwardWaits").UpdateOne(ctx, bson.M{"_id": owner},
		bson.M{"$max": bson.M{"until": until}}, options.Update().SetUpsert(true))
	return err
}
