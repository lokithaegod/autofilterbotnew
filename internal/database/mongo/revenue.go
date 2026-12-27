package mongo

import (
	"context"
	"fmt"
	"go.mongodb.org/mongo-driver/bson"
	"go.mongodb.org/mongo-driver/mongo"
	"go.mongodb.org/mongo-driver/mongo/options"
	"time"
)

// Each approved request is its own ledger entry. Never reconstruct payments from membership duration.
type PaidReceipt struct {
	User     int64     `bson:"user_id"`
	Username string    `bson:"payer_username"`
	Time     time.Time `bson:"resolved_at"`
	Paise    int64     `bson:"approved_amount_paise"`
	Days     int       `bson:"granted_days"`
}

func paidFilter() bson.M {
	return bson.M{"status": "approved", "approved_amount_paise": bson.M{"$gt": 0}, "resolved_at": bson.M{"$type": "date"}, "user_id": bson.M{"$gt": 0}}
}
func (c *Client) EnsureRevenueIndex(ctx context.Context) error {
	_, err := c.db.Collection("PremiumRequests").Indexes().CreateOne(ctx, mongo.IndexModel{Keys: bson.D{{Key: "status", Value: 1}, {Key: "resolved_at", Value: 1}, {Key: "_id", Value: 1}}})
	return err
}
func (c *Client) WalkPayments(ctx context.Context, visit func(PaidReceipt)) error {
	opts := options.Find().SetProjection(bson.M{"_id": 0, "user_id": 1, "payer_username": 1, "resolved_at": 1, "approved_amount_paise": 1, "granted_days": 1}).SetSort(bson.D{{Key: "resolved_at", Value: 1}, {Key: "_id", Value: 1}})
	cur, err := c.db.Collection("PremiumRequests").Find(ctx, paidFilter(), opts)
	if err != nil {
		return err
	}
	defer cur.Close(ctx)
	for cur.Next(ctx) {
		var p PaidReceipt
		if err := cur.Decode(&p); err != nil {
			return err
		}
		visit(p)
	}
	return cur.Err()
}

type PaidTotals struct{ Today, Month, Lifetime int64 }

func (c *Client) ApprovalTotals(ctx context.Context, user int64, day, month time.Time) (PaidTotals, error) {
	var totals PaidTotals
	filter := paidFilter()
	filter["$or"] = bson.A{bson.M{"resolved_at": bson.M{"$gte": month}}, bson.M{"user_id": user}}
	sum := func(op, field string, value any) bson.M {
		return bson.M{"$sum": bson.M{"$cond": bson.A{bson.M{op: bson.A{field, value}}, "$approved_amount_paise", 0}}}
	}
	cur, err := c.db.Collection("PremiumRequests").Aggregate(ctx, bson.A{bson.M{"$match": filter}, bson.M{"$group": bson.M{"_id": nil, "today": sum("$gte", "$resolved_at", day), "month": sum("$gte", "$resolved_at", month), "lifetime": sum("$eq", "$user_id", user)}}})
	if err != nil {
		return totals, err
	}
	defer cur.Close(ctx)
	if cur.Next(ctx) {
		err = cur.Decode(&totals)
	} else {
		err = cur.Err()
	}
	return totals, err
}

// The unique _id prevents duplicate monthly deliveries across restarts and overlapping deployments.
func (c *Client) ClaimRevenueReport(ctx context.Context, admin int64, month string) (bool, error) {
	_, err := c.db.Collection("PremiumReportDeliveries").InsertOne(ctx, bson.M{"_id": fmt.Sprintf("%d:%s", admin, month), "claimed_at": time.Now()})
	if mongo.IsDuplicateKeyError(err) {
		return false, nil
	}
	return err == nil, err
}
