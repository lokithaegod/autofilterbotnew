package mongo

import (
	"context"
	"crypto/sha256"
	"fmt"
	"time"

	"go.mongodb.org/mongo-driver/bson"
	"go.mongodb.org/mongo-driver/bson/primitive"
	"go.mongodb.org/mongo-driver/mongo"
	"go.mongodb.org/mongo-driver/mongo/options"
)

type AvailabilityAlert struct {
	ReadyFile       string             `bson:"ready_file,omitempty"`
	AutoUntil       time.Time          `bson:"auto_until,omitempty"`
	Generation      primitive.ObjectID `bson:"generation"`
	DeliveryStarted bool               `bson:"delivery_started"`
	ID              string             `bson:"_id"`
	UserID          int64              `bson:"user_id"`
	Title           string             `bson:"title"`
	Year            string             `bson:"year"`
	Audio           string             `bson:"audio"`
}

func (a AvailabilityAlert) key() string {
	return fmt.Sprintf("%d:%x", a.UserID, sha256.Sum256([]byte(a.Title+"\x00"+a.Year+"\x00"+a.Audio)))
}

const availabilityAlertsCollection = "AvailabilityAlerts"

func (c *Client) SaveAvailabilityAlert(ctx context.Context, a AvailabilityAlert, title string) error {
	_, err := c.db.Collection(availabilityAlertsCollection).UpdateOne(ctx, bson.M{"_id": a.key()}, bson.M{"$setOnInsert": bson.M{
		"user_id": a.UserID, "title": a.Title, "year": a.Year, "audio": a.Audio, "generation": primitive.NewObjectID(),
	}, "$set": bson.M{"request_title": title, "next_check": time.Now()}, "$unset": bson.M{"auto_until": ""}}, options.Update().SetUpsert(true))
	return err
}

func (c *Client) RemoveAvailabilityAlert(ctx context.Context, a AvailabilityAlert) (bool, error) {
	result, err := c.db.Collection(availabilityAlertsCollection).DeleteOne(ctx, bson.M{"_id": a.key()})
	return err == nil && result.DeletedCount == 1, err
}

func (c *Client) AvailabilityAlerts(ctx context.Context, userID int64, limit int64) ([]AvailabilityAlert, error) {
	filter := bson.M{"next_check": bson.M{"$lte": time.Now()}, "delivery_started": bson.M{"$ne": true}}
	if userID != 0 {
		filter = bson.M{"user_id": userID, "auto_until": bson.M{"$exists": false}}
	}
	cursor, err := c.db.Collection(availabilityAlertsCollection).Find(ctx, filter, options.Find().SetSort(bson.D{{Key: "next_check", Value: 1}, {Key: "_id", Value: 1}}).SetLimit(limit))
	if err != nil {
		return nil, err
	}
	defer cursor.Close(context.Background())
	var alerts []AvailabilityAlert
	err = cursor.All(ctx, &alerts)
	return alerts, err
}

func (a AvailabilityAlert) pendingFilter() bson.M {
	return bson.M{"_id": a.ID, "generation": a.Generation, "delivery_started": bson.M{"$ne": true}}
}

func (c *Client) DeferAvailabilityAlert(ctx context.Context, a AvailabilityAlert, next time.Time) error {
	_, err := c.db.Collection(availabilityAlertsCollection).UpdateOne(ctx, a.pendingFilter(), bson.M{"$set": bson.M{"next_check": next}})
	return err
}

// ClaimAvailabilityAlert records the attempt before contacting Telegram so
// overlapping processes and uncertain network responses cannot cause duplicate sends.
func (c *Client) ClaimAvailabilityAlert(ctx context.Context, a AvailabilityAlert) (bool, error) {
	result, err := c.db.Collection(availabilityAlertsCollection).UpdateOne(ctx, a.pendingFilter(), bson.M{"$set": bson.M{"delivery_started": true}})
	return err == nil && result.ModifiedCount == 1, err
}

func (c *Client) CompleteAvailabilityAlert(ctx context.Context, a AvailabilityAlert, retryAfter time.Duration, delivered bool) error {
	identity := bson.M{"_id": a.ID, "generation": a.Generation, "delivery_started": true}
	collection := c.db.Collection(availabilityAlertsCollection)
	if delivered {
		_, err := collection.DeleteOne(ctx, identity)
		return err
	}
	if retryAfter > 0 {
		_, err := collection.UpdateOne(ctx, identity, bson.M{"$set": bson.M{"delivery_started": false, "next_check": time.Now().Add(retryAfter)}})
		return err
	}
	return nil
}

func (c *Client) EnsureAvailabilityIndexes(ctx context.Context) error {
	_, err := c.db.Collection(availabilityAlertsCollection).Indexes().CreateMany(ctx, []mongo.IndexModel{
		{Keys: bson.D{{Key: "auto_until", Value: 1}}, Options: options.Index().SetExpireAfterSeconds(0)},
		{Keys: bson.D{{Key: "request_title", Value: 1}, {Key: "auto_until", Value: 1}}},
		{Keys: bson.D{{Key: "next_check", Value: 1}, {Key: "_id", Value: 1}}},
		{Keys: bson.D{{Key: "user_id", Value: 1}, {Key: "next_check", Value: 1}, {Key: "_id", Value: 1}}},
	})
	return err
}

// Use the same identity and delivery claim as /notify. An automatic request
// must never shorten a manual subscription or re-arm a claimed delivery.
func (c *Client) WatchImport(ctx context.Context, a AvailabilityAlert, title string, now time.Time) error {
	col := c.db.Collection(availabilityAlertsCollection)
	res, err := col.UpdateOne(ctx, bson.M{"_id": a.key()}, bson.M{"$setOnInsert": bson.M{
		"user_id": a.UserID, "title": a.Title, "year": a.Year, "audio": a.Audio, "generation": primitive.NewObjectID(),
		"request_title": title, "auto_until": now.Add(24 * time.Hour),
	}}, options.Update().SetUpsert(true))
	if err == nil && res.MatchedCount > 0 {
		_, err = col.UpdateOne(ctx, bson.M{"_id": a.key(), "auto_until": bson.M{"$exists": true}, "ready_file": bson.M{"$exists": false}}, bson.M{"$max": bson.M{"auto_until": now.Add(24 * time.Hour)}})
	}
	return err
}

// Match only indexed title keys. A conditional write binds the first matching
// file to each alert even when several qualities arrive together.
func (c *Client) ReadyImports(ctx context.Context, titles []string, id string, match func(AvailabilityAlert) bool) (int64, error) {
	col := c.db.Collection(availabilityAlertsCollection)
	cur, err := col.Find(ctx, bson.M{"request_title": bson.M{"$in": titles}, "$or": bson.A{bson.M{"auto_until": bson.M{"$gt": time.Now()}}, bson.M{"auto_until": bson.M{"$exists": false}}}, "delivery_started": bson.M{"$ne": true}, "ready_file": bson.M{"$exists": false}})
	if err != nil {
		return 0, err
	}
	defer cur.Close(ctx)
	var ids []primitive.ObjectID
	for cur.Next(ctx) {
		var a AvailabilityAlert
		if err := cur.Decode(&a); err != nil {
			return 0, err
		}
		if match(a) {
			ids = append(ids, a.Generation)
		}
	}
	if err := cur.Err(); err != nil || len(ids) == 0 {
		return 0, err
	}
	r, err := col.UpdateMany(ctx, bson.M{"request_title": bson.M{"$in": titles}, "generation": bson.M{"$in": ids}, "ready_file": bson.M{"$exists": false}, "delivery_started": bson.M{"$ne": true}}, bson.M{"$set": bson.M{"ready_file": id, "next_check": time.Now()}})
	if err != nil {
		return 0, err
	}
	return r.ModifiedCount, nil
}
