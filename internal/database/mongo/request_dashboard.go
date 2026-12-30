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
		requestDays:   {{{Key: "day", Value: 1}, {Key: "user", Value: 1}}, {{Key: "title", Value: 1}, {Key: "day", Value: 1}}},
		requestTitles: {{{Key: "status", Value: 1}, {Key: "discussionMiss", Value: -1}, {Key: "_id", Value: 1}}, {{Key: "dirty", Value: 1}, {Key: "dailyUsers", Value: 1}}, {{Key: "status", Value: 1}, {Key: "next", Value: 1}}, {{Key: "status", Value: 1}, {Key: "changed", Value: 1}}},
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
	return c.RecordScopedMiss(ctx, q, user, day, now, false)
}

func missUpdate(q RequestTitle, day, now time.Time, discussion bool) bson.M {
	latest := bson.M{"last": now, "expires": day.AddDate(0, 0, 32)}
	if discussion {
		latest["discussionMiss"] = now
	}
	return bson.M{
		"$setOnInsert": bson.M{"title": q.Title, "audio": q.Audio, "year": q.Year, "status": Pending, "next": now.Add(5 * time.Minute)},
		"$max":         latest,
	}
}

func (c *Client) RecordScopedMiss(ctx context.Context, q RequestTitle, user int64, day, now time.Time, discussion bool) error {
	id := fmt.Sprintf("%x", sha256.Sum256([]byte(q.Title+"\x00"+q.Year+"\x00"+q.Audio)))[:24]
	who := fmt.Sprintf("%x", sha256.Sum256([]byte(fmt.Sprintf("request:%d", user))))[:32]
	titles := c.db.Collection(requestTitles)
	var item RequestTitle
	err := titles.FindOneAndUpdate(ctx, bson.M{"_id": id}, missUpdate(q, day, now, discussion), options.FindOneAndUpdate().SetUpsert(true).SetReturnDocument(options.After)).Decode(&item)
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

func (c *Client) SetRequestStatus(ctx context.Context, id, from, to string, now time.Time) (bool, error) {
	update := bson.M{"status": to, "changed": now, "next": now}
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

// ClaimGroupMiss leases the newest pending title independently of the dashboard
// sweep. Private searches never advance the group's timestamp or retry window.
func (c *Client) ClaimGroupMiss(ctx context.Context, since, now time.Time, retry time.Duration) (RequestTitle, error) {
	var q RequestTitle
	if retry <= 0 || !since.Before(now) {
		return q, mongo.ErrNoDocuments
	}
	const stamp, lease = "discussionMiss", "discussionRetry"
	filter := bson.M{"status": Pending, stamp: bson.M{"$gte": since, "$lte": now}, "$or": bson.A{bson.M{lease: bson.M{"$exists": false}}, bson.M{lease: bson.M{"$lte": now}}}}
	err := c.db.Collection(requestTitles).FindOneAndUpdate(ctx, filter, bson.M{"$set": bson.M{lease: now.Add(retry)}}, options.FindOneAndUpdate().SetSort(bson.D{{Key: stamp, Value: -1}, {Key: "_id", Value: 1}})).Decode(&q)
	return q, err
}
