package mongo

import (
	"context"
	"crypto/sha256"
	"fmt"
	"strconv"
	"strings"
	"time"

	"github.com/Jisin0/autofilterbot/internal/functions"
	"go.mongodb.org/mongo-driver/bson"
	"go.mongodb.org/mongo-driver/mongo"
)

// Adopt only the explicitly requested pre-upgrade route. Never infer consent
// from other historical checkpoints. Existing jobs require an exact incident match.
func (c *Client) AdoptForwardCheckpoint(ctx context.Context, key string, admins []int64, route string) (bool, error) {
	jobs := c.db.Collection(forwardJobs)
	exists := jobs.FindOne(ctx, bson.M{"_id": key}).Err()
	if exists != nil && exists != mongo.ErrNoDocuments {
		return false, exists
	}
	var checkpoint string
	cur, err := c.db.Collection("AccountForwardProgress").Find(ctx, bson.M{"last": bson.M{"$gte": 90404, "$lt": 158096}, "copied": bson.M{"$gte": 75879}})
	if err != nil {
		return false, err
	}
	defer cur.Close(ctx)
	var job ForwardJob
	for cur.Next(ctx) {
		var row struct {
			ID string `bson:"_id"`
		}
		if err := cur.Decode(&row); err != nil {
			return false, err
		}
		owner, suffix, ok := strings.Cut(row.ID, "/")
		if !ok || fmt.Sprintf("%x", sha256.Sum256([]byte(suffix))) != route {
			continue
		}
		parts := strings.Split(suffix, "/")
		if len(parts) != 3 || parts[2] != "1" {
			continue
		}
		src, _ := strconv.ParseInt(parts[0], 10, 64)
		dst, _ := strconv.ParseInt(parts[1], 10, 64)
		if src <= 0 || dst <= 0 || src == dst {
			continue
		}
		for _, id := range admins {
			if id <= 0 || strconv.FormatInt(id, 10) != owner {
				continue
			}
			if job.Owner != 0 && job.Owner != id {
				return false, fmt.Errorf("ambiguous transfer owner")
			}
			checkpoint = row.ID
			channel := strconv.FormatInt(functions.MtprotoToChatId(src), 10)
			job = ForwardJob{Owner: id, Source: channel, EndSource: channel, Target: strconv.FormatInt(functions.MtprotoToChatId(dst), 10), First: 1, Last: 158096, DelaySeconds: 10}
		}
	}
	if err := cur.Err(); err != nil || job.Owner == 0 {
		return false, err
	}
	if exists == nil {
		// The initial rollout closed the recovered job on a failed destination
		// read at 19:58 IST. Restrict repair to that minute and exact checkpoint.
		when := time.Date(2026, 12, 31, 14, 28, 0, 0, time.UTC)
		if e := c.db.Collection("AccountForwardProgress").FindOne(ctx, bson.M{"_id": checkpoint, "last": 90404, "copied": 75879}).Err(); e != nil {
			if e == mongo.ErrNoDocuments {
				return false, nil
			}
			return false, e
		}
		result, e := jobs.UpdateOne(ctx, bson.M{"_id": key, "job": job, "lease": "", "active": false, "scan_repaired": bson.M{"$ne": true}, "until": bson.M{"$gte": when, "$lt": when.Add(time.Minute)}}, bson.M{"$set": bson.M{"active": true, "scan_repaired": true}})
		if e != nil {
			return false, e
		}
		return result.ModifiedCount == 1, nil
	}
	// Let the old pre-lease Render process drain before the first takeover.
	_, err = jobs.InsertOne(ctx, bson.M{"_id": key, "active": true, "job": job, "until": time.Now().Add(45 * time.Second)})
	if mongo.IsDuplicateKeyError(err) {
		return false, nil
	}
	return err == nil, err
}
