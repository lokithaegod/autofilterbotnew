package mongo

import (
	"context"
	"errors"

	"go.mongodb.org/mongo-driver/bson"
	"go.mongodb.org/mongo-driver/mongo"
	"go.mongodb.org/mongo-driver/mongo/options"
)

func (c *Client) SaveDonationQR(ctx context.Context, image []byte, format string) error {
	_, err := c.db.Collection("BotSettings").UpdateOne(ctx, bson.M{"_id": "donation_qr"},
		bson.M{"$set": bson.M{"image": image, "format": format}}, options.Update().SetUpsert(true))
	return err
}

func (c *Client) DonationQR(ctx context.Context) ([]byte, string, error) {
	var saved struct {
		Image  []byte
		Format string
	}
	err := c.db.Collection("BotSettings").FindOne(ctx, bson.M{"_id": "donation_qr"}).Decode(&saved)
	if errors.Is(err, mongo.ErrNoDocuments) {
		return nil, "", nil
	}
	return saved.Image, saved.Format, err
}
