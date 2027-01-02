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

const (
	requestTitles = "RequestTitles"
	requestDays   = "RequestDays"
	Pending       = "pending"
	Fulfilled     = "fulfilled"
	Ignored       = "ignored"
)

type RequestTitle struct {
	ID                         string `bson:"_id"`
	Title, Year, Audio, Status string
	Last, Changed              time.Time
	AdminReview                bool `bson:"admin_review,omitempty"`
	Alerted                    int
	DailyUsers                 int `bson:"dailyUsers"`
}
type RequestRow struct {
	Item            RequestTitle
	Users, Searches int
	First, Last     time.Time
}
type RequestReport struct {
	Rows                                                    []RequestRow
	Users, Searches, Pending, Fulfilled, Ignored, Completed int
}

func (c *Client) EnsureRequestIndexes(ctx context.Context) error {
	for name, keys := range map[string][]bson.D{
		requestDays:         {{{Key: "day", Value: 1}, {Key: "user", Value: 1}}, {{Key: "title", Value: 1}, {Key: "day", Value: 1}}},
		"ImportedDocuments": {},
		importQueue:         {{{Key: "last", Value: -1}, {Key: "_id", Value: 1}}},
		requestTitles:       {{{Key: "dirty", Value: 1}, {Key: "dailyUsers", Value: 1}}, {{Key: "status", Value: 1}, {Key: "next", Value: 1}}, {{Key: "status", Value: 1}, {Key: "changed", Value: 1}}},
	} {
		models := []mongo.IndexModel{{Keys: bson.D{{Key: "expires", Value: 1}}, Options: options.Index().SetExpireAfterSeconds(0)}}
		for _, key := range keys {
			models = append(models, mongo.IndexModel{Keys: key})
		}
		if _, err := c.db.Collection(name).Indexes().CreateMany(ctx, models); err != nil {
			return err
		}
	}
	return nil
}

// A single daily document per title and requester, without storing Telegram IDs.
// Use the caller's IST midnight as the day key, independently of server timezone.
func (c *Client) RecordMiss(ctx context.Context, q RequestTitle, user int64, day, now time.Time) error {
	id := importID(q)
	who := fmt.Sprintf("%x", sha256.Sum256([]byte(fmt.Sprintf("request:%d", user))))[:32]
	titles := c.db.Collection(requestTitles)
	var item RequestTitle
	err := titles.FindOneAndUpdate(ctx, bson.M{"_id": id}, bson.M{"$setOnInsert": bson.M{"title": q.Title, "audio": q.Audio, "year": q.Year, "status": Pending, "next": now.Add(5 * time.Minute)}, "$max": bson.M{"last": now, "expires": day.AddDate(0, 0, 32)}}, options.FindOneAndUpdate().SetUpsert(true).SetReturnDocument(options.After)).Decode(&item)
	if err != nil || item.Status == Ignored {
		return err
	}
	// A fresh miss after a previous fulfilment can indicate a removed file.
	if item.Status == Fulfilled && now.Sub(item.Changed) > 24*time.Hour {
		if _, err = c.SetRequestStatus(ctx, id, Fulfilled, Pending, now); err != nil {
			return err
		}
	}
	key := fmt.Sprintf("%s:%d:%s", id, day.Unix(), who)
	// Suppress retries inside one minute, including concurrent updates.
	accept := bson.M{"$lt": bson.A{bson.M{"$ifNull": bson.A{"$last", time.Unix(0, 0)}}, now.Add(-time.Minute)}}
	result, err := c.db.Collection(requestDays).UpdateOne(ctx, bson.M{"_id": key}, mongo.Pipeline{
		{{Key: "$set", Value: bson.M{"user": who, "title": id, "day": day, "expires": day.AddDate(0, 0, 31),
			"first": bson.M{"$ifNull": bson.A{"$first", now}},
			"last":  bson.M{"$cond": bson.A{accept, now, "$last"}},
			"hits":  bson.M{"$add": bson.A{bson.M{"$ifNull": bson.A{"$hits", 0}}, bson.M{"$cond": bson.A{accept, 1, 0}}}},
		}}},
	}, options.Update().SetUpsert(true))
	if err != nil {
		return err
	}
	if result.UpsertedCount > 0 && item.Alerted < 500 {
		_, err = titles.UpdateOne(ctx, bson.M{"_id": id}, bson.M{"$inc": bson.M{"dailyUsers": 1}, "$set": bson.M{"dirty": true}})
	}
	return err
}

func (c *Client) RequestByID(ctx context.Context, id string) (q RequestTitle, err error) {
	err = c.db.Collection(requestTitles).FindOne(ctx, bson.M{"_id": id}).Decode(&q)
	return
}

// One admin flag per pending title, regardless of the number of taps.
func (c *Client) FlagAdminRequest(ctx context.Context, q RequestTitle, now time.Time) (bool, error) {
	r, err := c.db.Collection(requestTitles).UpdateOne(ctx, bson.M{"_id": importID(q), "status": Pending}, bson.M{"$set": bson.M{"admin_review": true, "next": now}})
	return err == nil && r.MatchedCount == 1, err
}

func (c *Client) SetRequestStatus(ctx context.Context, id, from, to string, now time.Time) (bool, error) {
	update := bson.M{"admin_review": false, "status": to, "changed": now, "next": now}
	r, err := c.db.Collection(requestTitles).UpdateOne(ctx, bson.M{"_id": id, "status": from}, bson.M{"$set": update})
	return err == nil && r.ModifiedCount == 1, err
}

func (c *Client) RequestStats(ctx context.Context, start, end time.Time, id string) (out RequestReport, err error) {
	match := bson.M{"day": bson.M{"$gte": start, "$lt": end}}
	if id != "" {
		match["title"] = id
	}
	days := c.db.Collection(requestDays)
	pipeline := mongo.Pipeline{
		{{Key: "$match", Value: match}},
		{{Key: "$group", Value: bson.M{"_id": bson.M{"title": "$title", "user": "$user"}, "hits": bson.M{"$sum": "$hits"}, "first": bson.M{"$min": "$first"}, "last": bson.M{"$max": "$last"}}}},
		{{Key: "$group", Value: bson.M{"_id": "$_id.title", "users": bson.M{"$sum": 1}, "searches": bson.M{"$sum": "$hits"}, "first": bson.M{"$min": "$first"}, "last": bson.M{"$max": "$last"}}}},
		{{Key: "$lookup", Value: bson.M{"from": requestTitles, "localField": "_id", "foreignField": "_id", "as": "item"}}},
		{{Key: "$unwind", Value: "$item"}},
	}
	cur, err := days.Aggregate(ctx, pipeline)
	if err != nil {
		return out, err
	}
	defer cur.Close(ctx)
	if err = cur.All(ctx, &out.Rows); err != nil {
		return out, err
	}
	for _, r := range out.Rows {
		out.Searches += r.Searches
		switch r.Item.Status {
		case Pending:
			out.Pending++
		case Fulfilled:
			out.Fulfilled++
		case Ignored:
			out.Ignored++
		}
	}
	if id != "" {
		if len(out.Rows) > 0 {
			out.Users = out.Rows[0].Users
		}
		return out, nil
	}
	cur, err = days.Aggregate(ctx, mongo.Pipeline{
		{{Key: "$match", Value: match}}, {{Key: "$group", Value: bson.M{"_id": "$user"}}}, {{Key: "$count", Value: "users"}},
	})
	if err != nil {
		return out, err
	}
	defer cur.Close(ctx)
	if cur.Next(ctx) {
		var n struct{ Users int }
		if err = cur.Decode(&n); err != nil {
			return out, err
		}
		out.Users = n.Users
	}
	if err = cur.Err(); err != nil {
		return out, err
	}
	n, err := c.db.Collection(requestTitles).CountDocuments(ctx, bson.M{"status": Fulfilled, "changed": bson.M{"$gte": start, "$lt": end}})
	out.Completed = int(n)
	return out, err
}

// Lease one title at a time. A restart cannot lose work or starve older titles.
func (c *Client) NextRequest(ctx context.Context, now, start time.Time) (RequestTitle, error) {
	var q RequestTitle
	err := c.db.Collection(requestTitles).FindOneAndUpdate(ctx, bson.M{"status": Pending, "next": bson.M{"$lte": now}, "last": bson.M{"$gte": start}},
		bson.M{"$set": bson.M{"next": now.Add(30 * time.Minute)}}, options.FindOneAndUpdate().SetSort(bson.D{{Key: "next", Value: 1}})).Decode(&q)
	return q, err
}

func (c *Client) DemandCandidates(ctx context.Context) ([]RequestTitle, error) {
	cur, err := c.db.Collection(requestTitles).Find(ctx, bson.M{"status": Pending, "dailyUsers": bson.M{"$gte": 50}, "dirty": true}, options.Find().SetLimit(20))
	if err != nil {
		return nil, err
	}
	defer cur.Close(ctx)
	var rows []RequestTitle
	err = cur.All(ctx, &rows)
	return rows, err
}

func (c *Client) ClaimDemand(ctx context.Context, id string, level int) (bool, error) {
	f := bson.M{"_id": id, "status": Pending, "$or": bson.A{bson.M{"alerted": bson.M{"$exists": false}}, bson.M{"alerted": bson.M{"$lt": level}}}}
	res, err := c.db.Collection(requestTitles).UpdateOne(ctx, f, bson.M{"$set": bson.M{"alerted": level}})
	return err == nil && res.ModifiedCount == 1, err
}

func (c *Client) DemandChecked(ctx context.Context, q RequestTitle) error {
	_, err := c.db.Collection(requestTitles).UpdateOne(ctx, bson.M{"_id": q.ID, "dailyUsers": q.DailyUsers}, bson.M{"$unset": bson.M{"dirty": ""}})
	return err
}

const importQueue = "DiscussionImports"

func importID(q RequestTitle) string {
	return fmt.Sprintf("%x", sha256.Sum256([]byte(q.Title+"\x00"+q.Year+"\x00"+q.Audio)))[:24]
}

// A successful search can still be missing releases. Never count it as a miss.
func (c *Client) QueueImport(ctx context.Context, q RequestTitle, now time.Time) error {
	_, err := c.db.Collection(importQueue).UpdateOne(ctx, bson.M{"_id": importID(q)}, bson.M{"$max": bson.M{"last": now, "expires": now.Add(24 * time.Hour)}, "$setOnInsert": bson.M{"title": q.Title, "year": q.Year, "audio": q.Audio}}, options.Update().SetUpsert(true))
	return err
}

// Release backfill for the requested title only. The deployment window is
// shorter than the queue TTL. Never steal an active worker's lease.
func (c *Client) RetryHelloOnce(ctx context.Context, now time.Time) (bool, error) {
	q := RequestTitle{Title: "hello", Year: "2007"}
	filter := bson.M{"_id": importID(q), "pages_v2": bson.M{"$ne": true}, "stage": bson.M{"$ne": "checking"}}
	r, e := c.db.Collection(importQueue).UpdateOne(ctx, filter, bson.M{"$set": bson.M{"title": q.Title, "year": q.Year, "audio": "", "pages_v2": true, "priority": 1, "last": now, "expires": now.Add(24 * time.Hour), "stage": "waiting", "failed": false}, "$unset": bson.M{"retry": ""}}, options.Update().SetUpsert(true))
	if mongo.IsDuplicateKeyError(e) {
		return false, nil
	}
	return e == nil && (r.ModifiedCount+r.UpsertedCount) > 0, e
}
func (c *Client) ClaimImport(ctx context.Context, since, now time.Time, retry time.Duration) (RequestTitle, error) {
	var q RequestTitle
	filter := dueImports(since, now)
	err := c.db.Collection(importQueue).FindOneAndUpdate(ctx, filter, bson.M{"$unset": bson.M{"priority": ""}, "$set": bson.M{"retry": now.Add(retry), "failed": false, "stage": "checking"}}, options.FindOneAndUpdate().SetSort(bson.D{{Key: "priority", Value: -1}, {Key: "retry", Value: 1}, {Key: "last", Value: 1}, {Key: "_id", Value: 1}})).Decode(&q)
	if err != nil {
		return q, err
	}
	err = c.db.Collection(requestTitles).FindOne(ctx, bson.M{"_id": q.ID, "status": Ignored}).Err()
	if err == mongo.ErrNoDocuments {
		return q, nil
	}
	if err == nil {
		if e := c.ImportFinished(ctx, q.ID, "ignored", now); e != nil {
			return q, e
		}
		return q, mongo.ErrNoDocuments
	}
	return q, err
}

// Reserve before forwarding so a lost acknowledgement cannot duplicate a post.
func (c *Client) ReserveImport(ctx context.Context, doc int64) (bool, error) {
	r, e := c.db.Collection("ImportedDocuments").UpdateOne(ctx, bson.M{"_id": doc}, bson.M{"$setOnInsert": bson.M{"expires": time.Now().Add(6 * time.Hour)}}, options.Update().SetUpsert(true))
	return e == nil && r.UpsertedCount == 1, e
}

// An unconfirmed reservation expires so a failed send can be retried.
func (c *Client) ConfirmImport(ctx context.Context, doc int64) error {
	_, err := c.db.Collection("ImportedDocuments").UpdateOne(ctx, bson.M{"_id": doc}, bson.M{"$unset": bson.M{"expires": ""}, "$set": bson.M{"posted": time.Now()}})
	return err
}

// ReleaseRefusedImport only clears a temporary hold after a known non-send.
func (c *Client) ReleaseRefusedImport(ctx context.Context, doc int64) error {
	_, err := c.db.Collection("ImportedDocuments").DeleteOne(ctx, bson.M{"_id": doc, "posted": bson.M{"$exists": false}, "expires": bson.M{"$exists": true}})
	return err
}
