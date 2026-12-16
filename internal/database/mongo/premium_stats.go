package mongo

import (
	"context"
	"time"

	"go.mongodb.org/mongo-driver/bson"
)

type PremiumStats struct {
	Active, Expiring, Approved, Pending int64
}

func (c *Client) PremiumStatistics(ctx context.Context, now time.Time) (PremiumStats, error) {
	var stats PremiumStats
	members := c.db.Collection("PremiumMemberships")
	requests := c.db.Collection("PremiumRequests")
	var err error
	stats.Active, err = members.CountDocuments(ctx, bson.M{"expires_at": bson.M{"$gt": now}})
	if err != nil {
		return stats, err
	}
	stats.Expiring, err = members.CountDocuments(ctx, bson.M{"expires_at": bson.M{"$gt": now, "$lte": now.Add(7 * 24 * time.Hour)}})
	if err != nil {
		return stats, err
	}
	stats.Approved, err = requests.CountDocuments(ctx, bson.M{"status": "approved"})
	if err != nil {
		return stats, err
	}
	stats.Pending, err = requests.CountDocuments(ctx, bson.M{"status": "pending"})
	return stats, err
}
