package mongo

import (
	"context"
	"regexp"
	"sort"

	"github.com/Jisin0/autofilterbot/internal/model"
	"go.mongodb.org/mongo-driver/bson"
	"go.mongodb.org/mongo-driver/mongo"
	"go.mongodb.org/mongo-driver/mongo/options"
)

func visibleFiles() bson.M {
	return bson.M{"hidden": bson.M{"$ne": true}, "chat_id": bson.M{"$ne": model.PremiumChannelID}}
}

// FindManagedFiles includes hidden entries so an administrator can restore them.
func (c *Client) FindManagedFiles(ctx context.Context, title, sourcePath string, skip int64) ([]model.File, error) {
	var filter interface{} = movieSearchFilter(title, "")
	if sourcePath != "" {
		filter = bson.M{"file_link": bson.M{"$regex": sourcePostPattern(sourcePath), "$options": "i"}}
	}
	byID := map[string]model.File{}
	for _, collection := range c.fileCollection.allCollections {
		cursor, err := collection.Find(ctx, filter, options.Find().SetSort(bson.D{{Key: "_id", Value: 1}}).SetLimit(skip+9))
		if err != nil {
			return nil, err
		}
		var rows []model.File
		if err := cursor.All(ctx, &rows); err != nil {
			return nil, err
		}
		for _, file := range rows {
			if _, exists := byID[file.UniqueId]; !exists {
				byID[file.UniqueId] = file
			}
		}
	}
	files := make([]model.File, 0, len(byID))
	for _, file := range byID {
		files = append(files, file)
	}
	sort.Slice(files, func(i, j int) bool { return files[i].UniqueId < files[j].UniqueId })
	if skip >= int64(len(files)) {
		return nil, nil
	}
	return files[skip:min(skip+9, int64(len(files)))], nil
}

func (c *Client) GetManagedFile(ctx context.Context, id string) (*model.File, error) {
	cursor, err := c.fileCollection.Find(ctx, idFilter(id))
	if err != nil {
		return nil, err
	}
	defer cursor.Close(ctx)
	if !cursor.Next(ctx) {
		if err := cursor.Err(); err != nil {
			return nil, err
		}
		return nil, mongo.ErrNoDocuments
	}
	var file model.File
	if err := cursor.Decode(&file); err != nil {
		return nil, err
	}
	return &file, nil
}

func (c *Client) SetFileHidden(id string, hidden bool) (int64, error) {
	defer c.catalogRevision.Add(1)
	result, err := c.fileCollection.UpdateMany(c.ctx, idFilter(id), bson.M{"$set": bson.M{"hidden": hidden}})
	return result.ModifiedCount, err
}

func sourcePostPattern(path string) string {
	return `^(?:https?://)?(?:www\.)?t\.me/` + regexp.QuoteMeta(path) + `/?(?:[?#].*)?$`
}

// DeleteQueuedFile deletes only rows matching the source and ID confirmed by the admin.
func (c *Client) DeleteQueuedFile(ctx context.Context, file model.File) (int64, error) {
	defer c.catalogRevision.Add(1)
	result, err := c.fileCollection.DeleteMany(ctx, bson.M{
		"_id": file.UniqueId, "chat_id": file.ChatId, "file_link": file.MessageLink,
	})
	return result.DeletedCount, err
}
