package mongo

import (
	"context"
	"go.mongodb.org/mongo-driver/bson"
	"go.mongodb.org/mongo-driver/mongo"
	"go.mongodb.org/mongo-driver/mongo/options"
	"time"
)

const importActivity = "ImportActivity"
const importControl = "ImportControl"

type ImportEvent struct {
	At                time.Time
	Title, Kind, Name string
	Size              int64
	Post              int32
	Duplicates        int
}
type ImportSettings struct{ Paused, Muted bool }

func (c *Client) ImportSettings(ctx context.Context) (ImportSettings, error) {
	var s ImportSettings
	err := c.db.Collection(importControl).FindOne(ctx, bson.M{"_id": "settings"}).Decode(&s)
	if err == mongo.ErrNoDocuments {
		err = nil
	}
	return s, err
}
func (c *Client) SetImportSwitch(ctx context.Context, pause, value bool) error {
	field := "muted"
	if pause {
		field = "paused"
	}
	_, err := c.db.Collection(importControl).UpdateOne(ctx, bson.M{"_id": "settings"}, bson.M{"$set": bson.M{field: value}}, options.Update().SetUpsert(true))
	return err
}
func (c *Client) RecordImportEvent(ctx context.Context, e ImportEvent) error {
	_, err := c.db.Collection(importActivity).InsertOne(ctx, e)
	return err
}
func (c *Client) ImportEvents(ctx context.Context, start, end time.Time) ([]ImportEvent, error) {
	cur, err := c.db.Collection(importActivity).Find(ctx, bson.M{"at": bson.M{"$gte": start, "$lt": end}}, options.Find().SetSort(bson.D{{Key: "at", Value: -1}, {Key: "_id", Value: -1}}))
	if err != nil {
		return nil, err
	}
	defer cur.Close(ctx)
	var list []ImportEvent
	err = cur.All(ctx, &list)
	return list, err
}
func (c *Client) EnsureImportActivity(ctx context.Context) error {
	_, err := c.db.Collection(importActivity).Indexes().CreateOne(ctx, mongo.IndexModel{Keys: bson.D{{Key: "at", Value: 1}}, Options: options.Index().SetExpireAfterSeconds(32 * 86400)})
	return err
}
func dueImports(since, now time.Time) bson.M {
	return bson.M{"last": bson.M{"$gte": since, "$lte": now}, "$or": bson.A{
		bson.M{"retry": bson.M{"$exists": false}}, bson.M{"retry": bson.M{"$lte": now}},
		// Jobs blocked by the pre-sharing worker have no stage.
		bson.M{"stage": bson.M{"$exists": false}, "failed": true, "finished": bson.M{"$lte": now.Add(-15 * time.Minute)}},
	}}
}
func (c *Client) ImportPending(ctx context.Context, now time.Time) (int64, error) {
	return c.db.Collection(importQueue).CountDocuments(ctx, dueImports(now.Add(-24*time.Hour), now))
}

type PendingImport struct {
	RequestTitle `bson:",inline"`
	Stage        string
	Failed       bool
	Retry        time.Time
}

func (c *Client) PendingImports(ctx context.Context, now time.Time, page int) ([]PendingImport, error) {
	filter := dueImports(now.Add(-24*time.Hour), now)
	filter["$or"] = append(filter["$or"].(bson.A), bson.M{"failed": true}, bson.M{"stage": bson.M{"$in": bson.A{"checking", "waiting"}}})
	cur, e := c.db.Collection(importQueue).Find(ctx, filter, options.Find().SetSort(bson.D{{Key: "retry", Value: 1}, {Key: "last", Value: 1}, {Key: "_id", Value: 1}}).SetSkip(int64(page)*10).SetLimit(11))
	if e != nil {
		return nil, e
	}
	defer cur.Close(ctx)
	var out []PendingImport
	e = cur.All(ctx, &out)
	return out, e
}
func (c *Client) ImportFinished(ctx context.Context, id, stage string, now time.Time) error {
	delay := 6 * time.Hour
	switch stage {
	case "waiting":
		delay = time.Minute
	case "failed":
		delay = 15 * time.Minute
	}
	_, err := c.db.Collection(importQueue).UpdateOne(ctx, bson.M{"_id": id, "stage": "checking"}, bson.M{"$set": bson.M{"stage": stage, "retry": now.Add(delay), "failed": stage == "failed", "finished": now}})
	return err
}
func (c *Client) RetryImports(ctx context.Context, start, end time.Time) (int64, error) {
	res, err := c.db.Collection(importQueue).UpdateMany(ctx, bson.M{"failed": true, "finished": bson.M{"$gte": start, "$lt": end}, "expires": bson.M{"$gt": time.Now()}}, bson.M{"$unset": bson.M{"retry": "", "failed": ""}})
	if err != nil {
		return 0, err
	}
	return res.ModifiedCount, nil
}

// The unique report key prevents overlapping Render instances from sending twice.
func (c *Client) ClaimImportReport(ctx context.Context, key string, now time.Time) (bool, error) {
	_, err := c.db.Collection(importControl).UpdateOne(ctx, bson.M{"_id": key, "sent": bson.M{"$ne": true}, "$or": bson.A{bson.M{"until": bson.M{"$exists": false}}, bson.M{"until": bson.M{"$lte": now}}}}, bson.M{"$set": bson.M{"until": now.Add(5 * time.Minute)}}, options.Update().SetUpsert(true))
	if mongo.IsDuplicateKeyError(err) {
		return false, nil
	}
	return err == nil, err
}
func (c *Client) FinishImportReport(ctx context.Context, key string) error {
	_, err := c.db.Collection(importControl).UpdateOne(ctx, bson.M{"_id": key}, bson.M{"$set": bson.M{"sent": true}})
	return err
}

// ImportCounts exposes only operational totals. Confirmed documents also cover
// successful posts made before the detailed import history was introduced.
func (c *Client) ImportCounts(ctx context.Context, since time.Time) (posted, requests, events int64, err error) {
	posted, err = c.db.Collection("ImportedDocuments").CountDocuments(ctx, bson.M{"posted": bson.M{"$gte": since}})
	if err != nil {
		return
	}
	requests, err = c.db.Collection(importQueue).CountDocuments(ctx, bson.M{"last": bson.M{"$gte": since}})
	if err != nil {
		return
	}
	events, err = c.db.Collection(importActivity).CountDocuments(ctx, bson.M{"at": bson.M{"$gte": since}})
	return
}

// During a rolling deployment, wait for the previous forwarding owner to
// release the account instead of opening another Telegram session.
func (c *Client) ImportAccountReserved(ctx context.Context, key string) (bool, error) {
	err := c.db.Collection(forwardJobs).FindOne(ctx, bson.M{"_id": key, "$or": bson.A{bson.M{"active": true}, bson.M{"until": bson.M{"$gt": time.Now()}}}}).Err()
	if err == mongo.ErrNoDocuments {
		return false, nil
	}
	return err == nil, err
}
