package mongo

import (
	"context"
	"errors"
	"time"

	"go.mongodb.org/mongo-driver/bson"
	"go.mongodb.org/mongo-driver/mongo"
	"go.mongodb.org/mongo-driver/mongo/options"
)

// ForwardJob contains routing metadata only. Credentials stay in the environment.
type ForwardJob struct {
	Owner                     int64
	Source, EndSource, Target string
	First, Last               int64
	DelaySeconds              int64
	Paused                    bool
	Lease                     string `bson:"-"`
}

const forwardJobs = "AccountForwardJobs"
const forwardLease = 90 * time.Second

func (c *Client) StartForwardJob(ctx context.Context, key string, j ForwardJob) error {
	_, err := c.db.Collection(forwardJobs).UpdateOne(ctx, bson.M{"_id": key, "active": bson.M{"$ne": true}, "until": bson.M{"$lte": time.Now()}}, bson.M{"$set": bson.M{"active": true, "job": j, "lease": j.Lease, "until": time.Now().Add(forwardLease)}}, options.Update().SetUpsert(true))
	return err
}

func (c *Client) RecoverForwardJob(ctx context.Context, key, lease string) (ForwardJob, bool, error) {
	col := c.db.Collection(forwardJobs)
	now := time.Now()
	var doc struct{ Job ForwardJob }
	err := col.FindOneAndUpdate(ctx, bson.M{"_id": key, "active": true, "until": bson.M{"$lte": now}}, bson.M{"$set": bson.M{"lease": lease, "until": now.Add(forwardLease)}}).Decode(&doc)
	if errors.Is(err, mongo.ErrNoDocuments) {
		err = col.FindOne(ctx, bson.M{"_id": key, "active": true}).Err()
		if errors.Is(err, mongo.ErrNoDocuments) {
			return ForwardJob{}, false, nil
		}
		return ForwardJob{}, true, err
	}
	if err != nil {
		return ForwardJob{}, true, err
	}
	doc.Job.Lease = lease
	return doc.Job, true, nil
}

// Only the holder may renew, pin the resolved channels, or change intent.
func (c *Client) ForwardJobAction(ctx context.Context, key, lease, action string, channels ...string) error {
	now := time.Now()
	filter := bson.M{"_id": key, "lease": lease, "active": true, "until": bson.M{"$gt": now}}
	set := bson.M{}
	switch action {
	case "pause", "resume":
		set["job.paused"] = action == "pause"
	case "stop":
		set["active"] = false
	case "finish", "release":
		delete(filter, "active")
		set["until"] = now
		set["lease"] = ""
		if action == "finish" {
			set["active"] = false
		}
	case "pin":
		if len(channels) != 2 {
			return errors.New("missing channel pair")
		}
		set["job.source"], set["job.endsource"], set["job.target"] = channels[0], channels[0], channels[1]
	case "renew", "send":
		if action == "send" {
			filter["job.paused"] = false
		}
		set["until"] = now.Add(forwardLease)
	default:
		return errors.New("unknown forwarding action")
	}
	r, err := c.db.Collection(forwardJobs).UpdateOne(ctx, filter, bson.M{"$set": set})
	if err != nil {
		return err
	}
	if r.MatchedCount != 1 {
		return errors.New("inactive account transfer or expired lease")
	}
	return nil
}
