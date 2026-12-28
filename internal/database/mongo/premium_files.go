package mongo

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"strconv"

	"github.com/Jisin0/autofilterbot/internal/functions"
	"github.com/Jisin0/autofilterbot/internal/model"
	"go.mongodb.org/mongo-driver/bson"
	"go.mongodb.org/mongo-driver/mongo"
	"go.mongodb.org/mongo-driver/mongo/options"
)

func (c *Client) savePremiumFile(f *model.File) error {
	// MTProto imports and live updates can assign different record IDs to
	// the same channel post. Give it a stable ID based on its source link.
	identity := f.UniqueId
	if link, err := functions.ParseMessageLink(f.MessageLink); err == nil && link.MessageId > 0 {
		identity = "post:" + strconv.FormatInt(link.MessageId, 10)
	}
	hash := sha256.Sum256([]byte(identity))
	file := *f
	file.UniqueId = model.PremiumFilePrefix + hex.EncodeToString(hash[:9])
	_, err := c.db.Collection("PremiumFiles").ReplaceOne(c.ctx, bson.M{"_id": file.UniqueId},
		&file, options.Replace().SetUpsert(true))
	return err
}

func (c *Client) SearchPremiumFiles(ctx context.Context, title, year string, limit int64) (*mongo.Cursor, error) {
	filters := bson.A{movieSearchFilter(title, year), excludeSRT(), bson.M{"chat_id": model.PremiumChannelID, "hidden": bson.M{"$ne": true}}}
	if filter := episodeTitleConstraint(title); filter != nil {
		filters = append(filters, filter)
	}
	return c.db.Collection("PremiumFiles").Find(ctx, bson.M{"$and": filters},
		options.Find().SetSort(bson.M{"time": -1}).SetLimit(limit))
}

func (c *Client) GetPremiumFile(ctx context.Context, id string) (*model.File, error) {
	var file model.File
	err := c.db.Collection("PremiumFiles").FindOne(ctx, bson.M{
		"_id": id, "chat_id": model.PremiumChannelID, "hidden": bson.M{"$ne": true},
	}).Decode(&file)
	return &file, err
}
