package mongo

import (
	"context"
	"crypto/sha256"
	"fmt"
	"time"

	"go.mongodb.org/mongo-driver/bson"
	"go.mongodb.org/mongo-driver/mongo"
	"go.mongodb.org/mongo-driver/mongo/options"
)

type Metric struct {
	Name  string
	Count int64
}
type Usage struct {
	Users, Searches, Deliveries int64
	Top, Files, Languages       []Metric
}

const metrics = "DailyBotMetrics"

func (c *Client) EnsureMetricIndexes(ctx context.Context) error {
	_, err := c.db.Collection(metrics).Indexes().CreateMany(ctx, []mongo.IndexModel{
		{Keys: bson.D{{Key: "day", Value: 1}}, Options: options.Index().SetExpireAfterSeconds(35 * 86400)},
		{Keys: bson.D{{Key: "kind", Value: 1}, {Key: "day", Value: 1}}},
	})
	return err
}

// No document joins a user to a search term or filename.
func (c *Client) RecordUsage(ctx context.Context, day time.Time, user int64, kind, name, lang string) error {
	coll := c.db.Collection(metrics)
	var ops []mongo.WriteModel
	add := func(kind, name string) {
		id := fmt.Sprintf("%d/%s/%x", day.Unix(), kind, sha256.Sum256([]byte(name)))
		ops = append(ops, mongo.NewUpdateOneModel().SetFilter(bson.M{"_id": id}).SetUpdate(bson.M{"$setOnInsert": bson.M{"day": day, "kind": kind, "name": name}, "$inc": bson.M{"count": 1}}).SetUpsert(true))
	}
	add("active", fmt.Sprintf("%x", sha256.Sum256([]byte(fmt.Sprintf("%d/%d", day.Unix(), user)))))
	add(kind, name)
	if lang != "" {
		add("language", lang)
	}
	_, err := coll.BulkWrite(ctx, ops, options.BulkWrite().SetOrdered(false))
	return err
}

func (c *Client) UsageSince(ctx context.Context, start time.Time) (Usage, error) {
	var u Usage
	coll := c.db.Collection(metrics)
	cur, err := coll.Aggregate(ctx, mongo.Pipeline{
		{{Key: "$match", Value: bson.M{"day": bson.M{"$gte": start}}}},
		{{Key: "$group", Value: bson.M{"_id": bson.M{"kind": "$kind", "name": "$name"}, "count": bson.M{"$sum": "$count"}}}},
		{{Key: "$sort", Value: bson.D{{Key: "count", Value: -1}, {Key: "_id.name", Value: 1}}}},
		{{Key: "$group", Value: bson.M{"_id": "$_id.kind", "total": bson.M{"$sum": "$count"}, "users": bson.M{"$sum": 1}, "top": bson.M{"$firstN": bson.M{"input": bson.M{"name": "$_id.name", "count": "$count"}, "n": 5}}}}},
	})
	if err != nil {
		return u, err
	}
	defer cur.Close(ctx)
	for cur.Next(ctx) {
		var row struct {
			Kind         string `bson:"_id"`
			Users, Total int64
			Top          []Metric
		}
		if err := cur.Decode(&row); err != nil {
			return u, err
		}
		switch row.Kind {
		case "active":
			u.Users = row.Users
		case "search":
			u.Top = row.Top
			u.Searches = row.Total
		case "file":
			u.Files = row.Top
			u.Deliveries = row.Total
		case "language":
			u.Languages = row.Top
		}
	}
	return u, cur.Err()
}

func (c *Client) InsertSuggestedAlias(ctx context.Context, alias, title string) (bool, error) {
	defer c.catalogRevision.Add(1)
	res, err := c.db.Collection(titleAliasCollection).UpdateOne(ctx, bson.M{"_id": alias}, bson.M{"$setOnInsert": bson.M{"title": title}}, options.Update().SetUpsert(true))
	return err == nil && res.UpsertedCount == 1, err
}

func (c *Client) RejectSuggestion(ctx context.Context, key string) error {
	_, err := c.db.Collection("RejectedAliasSuggestions").UpdateOne(ctx, bson.M{"_id": key}, bson.M{"$set": bson.M{"rejected": true}}, options.Update().SetUpsert(true))
	return err
}

func (c *Client) SuggestionRejected(ctx context.Context, key string) (bool, error) {
	n, err := c.db.Collection("RejectedAliasSuggestions").CountDocuments(ctx, bson.M{"_id": key})
	return n > 0, err
}

// Record only daily membership totals, never member identities.
func (c *Client) SnapshotSupporters(ctx context.Context, day time.Time) error {
	n, err := c.db.Collection("PremiumMemberships").CountDocuments(ctx, bson.M{"expires_at": bson.M{"$gt": time.Now()}})
	if err != nil {
		return err
	}
	_, err = c.db.Collection(metrics).UpdateOne(ctx, bson.M{"_id": fmt.Sprintf("support/%d", day.Unix())}, bson.M{"$setOnInsert": bson.M{"day": day, "kind": "support", "count": n}}, options.Update().SetUpsert(true))
	return err
}

func (c *Client) SupporterBaseline(ctx context.Context, start time.Time) (int64, time.Time, error) {
	var row struct {
		Count int64
		Day   time.Time
	}
	err := c.db.Collection(metrics).FindOne(ctx, bson.M{"day": bson.M{"$gte": start}, "kind": "support"}, options.FindOne().SetSort(bson.D{{Key: "day", Value: 1}})).Decode(&row)
	if err == mongo.ErrNoDocuments {
		return 0, time.Time{}, nil
	}
	return row.Count, row.Day, err
}
