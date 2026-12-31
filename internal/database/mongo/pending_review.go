package mongo

import (
	"context"
	"encoding/base64"
	"encoding/hex"
	"strings"
	"time"

	"go.mongodb.org/mongo-driver/bson"
	"go.mongodb.org/mongo-driver/bson/primitive"
	"go.mongodb.org/mongo-driver/mongo"
	"go.mongodb.org/mongo-driver/mongo/options"
)

type PendingReceipt struct {
	ID       any       `bson:"_id"`
	User     int64     `bson:"user_id"`
	Username string    `bson:"payer_username"`
	Created  time.Time `bson:"created_at"`
	File     string    `bson:"receipt_file"`
	Document bool      `bson:"receipt_document"`
}

// Compact the existing digest so old requests fit Telegram's callback limit.
func (p PendingReceipt) Token() string {
	if id, ok := p.ID.(primitive.ObjectID); ok {
		return "o_" + id.Hex()
	}
	raw, _ := p.ID.(string)
	b, e := hex.DecodeString(raw)
	if e != nil || len(b) != 32 {
		return ""
	}
	return "p_" + base64.RawURLEncoding.EncodeToString(b)
}
func IsReviewToken(ref string) bool {
	if len(ref) == 26 && strings.HasPrefix(ref, "o_") {
		_, err := primitive.ObjectIDFromHex(ref[2:])
		return err == nil
	}
	if len(ref) != 45 || !strings.HasPrefix(ref, "p_") {
		return false
	}
	decoded, e := base64.RawURLEncoding.Strict().DecodeString(ref[2:])
	return e == nil && len(decoded) == 32
}
func paymentKey(ref string) any {
	if IsReviewToken(ref) {
		if strings.HasPrefix(ref, "o_") {
			id, _ := primitive.ObjectIDFromHex(ref[2:])
			return id
		}
		b, _ := base64.RawURLEncoding.DecodeString(ref[2:])
		return hex.EncodeToString(b)
	}
	return premiumCodeHash(ref)
}

const ReceiptPageSize = 8

func (c *Client) PendingReceipts(ctx context.Context, page int64) ([]PendingReceipt, error) {
	opts := options.Find().SetSort(bson.D{{Key: "created_at", Value: 1}, {Key: "_id", Value: 1}}).SetSkip(page * ReceiptPageSize).SetLimit(ReceiptPageSize + 1)
	cur, err := c.db.Collection("PremiumRequests").Find(ctx, bson.M{"status": "pending"}, opts)
	if err != nil {
		return nil, err
	}
	defer cur.Close(ctx)
	var rows []PendingReceipt
	err = cur.All(ctx, &rows)
	return rows, err
}
func (c *Client) ReceiptByToken(ctx context.Context, ref string) (PendingReceipt, error) {
	var p PendingReceipt
	if !IsReviewToken(ref) {
		return p, nil
	}
	err := c.db.Collection("PremiumRequests").FindOne(ctx, bson.M{"_id": paymentKey(ref), "status": "pending"}).Decode(&p)
	if err == mongo.ErrNoDocuments {
		return PendingReceipt{}, nil
	}
	return p, err
}
