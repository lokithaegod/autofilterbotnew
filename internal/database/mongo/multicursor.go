package mongo

import (
	"context"
	"sync"

	"github.com/Jisin0/autofilterbot/internal/database"
	"go.mongodb.org/mongo-driver/mongo"
	"go.mongodb.org/mongo-driver/mongo/options"
)

// Ensure *MultiCursor implements database.Cursor.
var _ database.Cursor = (*MultiCursor)(nil)

// MultiCursor orchestrates mongodb queries to multiple collections as a single virtual colllection implementing database.Cursor.
type MultiCursor struct {
	mu  sync.Mutex
	err error

	// current cursor that is being queried and data being fetched.
	currentCursor *mongo.Cursor
	// collections that have not been queried yet.
	remainingCollections []*mongo.Collection
	// filter to query collections.
	filter interface{}
	// find options
	opts []*options.FindOptions
}

// Next loads the next document into the current cursor or quries the next collection if available. It returns false if all collections were exhausted.
func (c *MultiCursor) Next(ctx context.Context) bool {
	c.mu.Lock()
	defer c.mu.Unlock()

	for c.currentCursor != nil && c.err == nil {
		if c.currentCursor.Next(ctx) {
			return true
		}
		if c.err = c.currentCursor.Err(); c.err != nil || len(c.remainingCollections) == 0 {
			return false
		}
		if c.err = c.currentCursor.Close(ctx); c.err != nil {
			return false
		}
		col := c.remainingCollections[0]
		c.remainingCollections = c.remainingCollections[1:]
		c.currentCursor, c.err = col.Find(ctx, c.filter, c.opts...)
	}
	return false
}

// Err reports the first failed read across the configured collections.
func (c *MultiCursor) Err() error {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.err
}

// Decode unmarshals the current document into the value pointed to by v.
// The value v must be a pointer to a struct or map.
func (c *MultiCursor) Decode(v interface{}) error {
	c.mu.Lock()
	defer c.mu.Unlock()

	return c.currentCursor.Decode(v)
}

// Close closes the cursor, releasing any resources associated with it.
// It should be called after the cursor is no longer needed.
func (c *MultiCursor) Close(ctx context.Context) error {
	c.mu.Lock()
	defer c.mu.Unlock()

	if c.currentCursor == nil {
		return nil
	}
	return c.currentCursor.Close(ctx)
}
