package mongo

import (
	"context"
	"errors"
	"time"

	"go.mongodb.org/mongo-driver/bson"
	"go.mongodb.org/mongo-driver/bson/primitive"
	"go.mongodb.org/mongo-driver/mongo"
	"go.mongodb.org/mongo-driver/mongo/options"
)

const seriesFollows = "SeriesFollows"

type SeriesFollow struct {
	ID    primitive.ObjectID `bson:"_id"`
	User  int64
	Title string
	Seen  []string
	Next  time.Time
	Muted bool
}

func (c *Client) EnsureSeriesIndexes(ctx context.Context) error {
	_, err := c.db.Collection(seriesFollows).Indexes().CreateMany(ctx, []mongo.IndexModel{
		{Keys: bson.D{{Key: "user", Value: 1}, {Key: "title", Value: 1}}, Options: options.Index().SetUnique(true)},
		{Keys: bson.D{{Key: "muted", Value: 1}, {Key: "next", Value: 1}}},
	})
	return err
}

func (c *Client) FollowSeries(ctx context.Context, user int64, title string, seen []string) (bool, error) {
	r, err := c.db.Collection(seriesFollows).UpdateOne(ctx, bson.M{"user": user, "title": title}, bson.M{"$setOnInsert": bson.M{"seen": seen, "muted": false, "next": time.Now().Add(5 * time.Minute)}}, options.Update().SetUpsert(true))
	return err == nil && r.UpsertedCount > 0, err
}

func (c *Client) UserSeries(ctx context.Context, user int64) ([]SeriesFollow, error) {
	cur, err := c.db.Collection(seriesFollows).Find(ctx, bson.M{"user": user}, options.Find().SetSort(bson.D{{Key: "title", Value: 1}}).SetProjection(bson.M{"seen": 0}))
	if err != nil {
		return nil, err
	}
	defer cur.Close(ctx)
	var list []SeriesFollow
	err = cur.All(ctx, &list)
	return list, err
}

func (c *Client) ChangeSeries(ctx context.Context, user int64, id primitive.ObjectID, mode string) error {
	f := bson.M{"_id": id, "user": user}
	coll := c.db.Collection(seriesFollows)
	if mode == "remove" {
		_, err := coll.DeleteOne(ctx, f)
		return err
	}
	_, err := coll.UpdateOne(ctx, f, bson.M{"$set": bson.M{"muted": mode == "mute"}})
	return err
}

func (c *Client) ClaimSeries(ctx context.Context) (SeriesFollow, error) {
	var item SeriesFollow
	err := c.db.Collection(seriesFollows).FindOneAndUpdate(ctx, bson.M{"muted": false, "next": bson.M{"$lte": time.Now()}}, bson.M{"$set": bson.M{"next": time.Now().Add(10 * time.Minute)}}, options.FindOneAndUpdate().SetSort(bson.D{{Key: "next", Value: 1}})).Decode(&item)
	if errors.Is(err, mongo.ErrNoDocuments) {
		return SeriesFollow{}, nil
	}
	return item, err
}

func (c *Client) MarkEpisodes(ctx context.Context, item SeriesFollow, codes []string) (bool, error) {
	r, err := c.db.Collection(seriesFollows).UpdateOne(ctx, bson.M{"_id": item.ID, "muted": false}, bson.M{"$addToSet": bson.M{"seen": bson.M{"$each": codes}}})
	return err == nil && r.ModifiedCount > 0, err
}

func (c *Client) RetryEpisodes(ctx context.Context, item SeriesFollow, codes []string, retry time.Duration) error {
	_, err := c.db.Collection(seriesFollows).UpdateOne(ctx, bson.M{"_id": item.ID}, bson.M{"$pullAll": bson.M{"seen": codes}, "$max": bson.M{"next": time.Now().Add(retry)}})
	return err
}
