package mongo

import (
	"go.mongodb.org/mongo-driver/bson"
	"testing"
	"time"
)

func TestGroupMissIsolation(t *testing.T) {
	now := time.Now()
	q := RequestTitle{Title: "example"}
	for _, id := range []bool{false, true} {
		max := missUpdate(q, now, now, id)["$max"].(bson.M)
		if _, ok := max["discussionMiss"]; ok != id {
			t.Fatal(id, max)
		}
		if !id && len(max) != 2 {
			t.Fatal(max)
		}
	}
}
