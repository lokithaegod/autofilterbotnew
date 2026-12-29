package mongo

import (
	"context"
	"errors"
	"regexp"
	"strings"

	"go.mongodb.org/mongo-driver/bson"
	"go.mongodb.org/mongo-driver/mongo"
	"go.mongodb.org/mongo-driver/mongo/options"
)

const titleAliasCollection = "TitleAliases"

type TitleAlias struct {
	Alias string `bson:"_id"`
	Title string `bson:"title"`
}

func (c *Client) FindTitleAlias(ctx context.Context, alias string) (string, error) {
	var row TitleAlias
	err := c.db.Collection(titleAliasCollection).FindOne(ctx, bson.M{"_id": alias}).Decode(&row)
	if errors.Is(err, mongo.ErrNoDocuments) {
		return "", nil
	}
	return row.Title, err
}

func (c *Client) SaveTitleAlias(ctx context.Context, alias, title string) error {
	defer c.catalogRevision.Add(1)
	_, err := c.db.Collection(titleAliasCollection).UpdateOne(ctx, bson.M{"_id": alias},
		bson.M{"$set": bson.M{"title": title}}, options.Update().SetUpsert(true))
	return err
}

func (c *Client) DeleteTitleAlias(ctx context.Context, alias string) (bool, error) {
	defer c.catalogRevision.Add(1)
	result, err := c.db.Collection(titleAliasCollection).DeleteOne(ctx, bson.M{"_id": alias})
	if err != nil {
		return false, err
	}
	return result.DeletedCount > 0, nil
}

func (c *Client) ListTitleAliases(ctx context.Context, after string) ([]TitleAlias, error) {
	filter := bson.M{"_id": bson.M{"$gt": after}}
	cursor, err := c.db.Collection(titleAliasCollection).Find(ctx, filter,
		options.Find().SetSort(bson.D{{Key: "_id", Value: 1}}).SetLimit(13))
	if err != nil {
		return nil, err
	}
	var rows []TitleAlias
	err = cursor.All(ctx, &rows)
	return rows, err
}

// RelatedTitleAliases also finds joined words and reverse mappings.
func (c *Client) RelatedTitleAliases(ctx context.Context, title string, targets []string) ([]TitleAlias, error) {
	letters := strings.Split(strings.ReplaceAll(title, " ", ""), "")
	for i, ch := range letters {
		letters[i] = regexp.QuoteMeta(ch)
	}
	match := bson.M{"$regex": "^" + strings.Join(letters, " *") + "$"}
	filter := bson.M{"$or": bson.A{bson.M{"_id": match}, bson.M{"title": match}, bson.M{"title": bson.M{"$in": targets}}}}
	cur, err := c.db.Collection(titleAliasCollection).Find(ctx, filter, options.Find().SetSort(bson.D{{Key: "_id", Value: 1}}).SetLimit(10))
	if err != nil {
		return nil, err
	}
	defer cur.Close(ctx)
	var rows []TitleAlias
	err = cur.All(ctx, &rows)
	return rows, err
}

// Apply only the change shown to the approving admin.
func (c *Client) ApproveTitleAlias(ctx context.Context, alias, before, after string) (bool, error) {
	defer c.catalogRevision.Add(1)
	if before == "" {
		return c.InsertSuggestedAlias(ctx, alias, after)
	}
	res, err := c.db.Collection(titleAliasCollection).UpdateOne(ctx, bson.M{"_id": alias, "title": before}, bson.M{"$set": bson.M{"title": after}})
	return err == nil && res.ModifiedCount == 1, err
}
